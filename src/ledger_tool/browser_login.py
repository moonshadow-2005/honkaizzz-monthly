"""Open an isolated official account window and wait for manual login."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import time

import requests
import websocket
from .cdp_client import CDP

LOGIN_URL = 'https://user.mihoyo.com/#/login'


class LoginError(RuntimeError):
    pass


def find_browser():
    candidates = []
    if os.name == 'nt':
        import winreg
        for name in ['msedge.exe', 'chrome.exe']:
            for hive in [winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE]:
                for view in [winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY]:
                    try:
                        key = winreg.OpenKey(hive, rf'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{name}',
                                             0, winreg.KEY_READ | view)
                        with key:
                            candidates.append(Path(winreg.QueryValue(key, None).strip('"')))
                    except OSError:
                        pass
        for variable in ['PROGRAMFILES(X86)', 'PROGRAMFILES', 'LOCALAPPDATA']:
            parent = os.environ.get(variable)
            if parent:
                for relative in ['Microsoft/Edge/Application/msedge.exe', 'Google/Chrome/Application/chrome.exe']:
                    candidates.append(Path(parent) / relative)
    for name in ['msedge', 'chrome', 'microsoft-edge', 'google-chrome', 'chromium']:
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    for path in candidates:
        if path.is_file():
            return path
    raise LoginError('没有找到 Microsoft Edge 或 Google Chrome，请先安装其中一个浏览器。')


def free_port():
    with socket.socket() as handle:
        handle.bind(('127.0.0.1', 0))
        return handle.getsockname()[1]


class OfficialLogin:
    def __init__(self, log=print, browser=None, timeout=600, headless=False):
        self.log = log
        self.browser = Path(browser) if browser else find_browser()
        self.timeout = timeout
        self.headless = headless
        self.port = free_port()
        self.profile = None
        self.process = None

    def start(self):
        self.profile = Path(tempfile.mkdtemp(prefix='mihoyo-ledger-login-'))
        flags = [str(self.browser), f'--remote-debugging-port={self.port}',
                 '--remote-debugging-address=127.0.0.1',
                 f'--remote-allow-origins=http://localhost:{self.port}',
                 f'--user-data-dir={self.profile}', '--no-first-run', '--no-default-browser-check',
                 '--disable-extensions', '--window-size=1040,820', '--new-window']
        flags.append('--inprivate' if 'edge' in self.browser.name.lower() else '--incognito')
        if self.headless:
            flags.extend(['--headless=new', '--disable-gpu'])
        flags.append(LOGIN_URL)
        try:
            self.process = subprocess.Popen(flags, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            raise LoginError('浏览器启动失败，请检查浏览器是否可正常打开。') from error
        session = requests.Session(); session.trust_env = False
        try:
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                try:
                    response = session.get(f'http://127.0.0.1:{self.port}/json/list', timeout=1)
                    if response.ok:
                        return self.port
                except requests.RequestException:
                    pass
                time.sleep(.3)
        finally:
            session.close()
        raise LoginError('浏览器调试连接未就绪。请关闭本工具新打开的窗口，然后重新启动。')

    def wait(self):
        self.log('请在官方页面完成登录；登录成功后会自动拉取，无需复制 Cookie 或返回按确认。')
        deadline = time.monotonic() + self.timeout
        last_notice = time.monotonic()
        last_click = 0
        unavailable_since = None
        while time.monotonic() < deadline:
            client = None
            try:
                client = CDP(self.port, timeout=3)
                unavailable_since = None
                names = {cookie['name'] for cookie in client.call('Network.getCookies', {
                    'urls': ['https://api-takumi.mihoyo.com/']}).get('cookies', [])}
                if names & {'cookie_token', 'cookie_token_v2', 'ltoken', 'ltoken_v2'}:
                    self.log('已识别官方登录状态，开始读取已绑定角色。')
                    return self.port
                # Only open the official login dialog; never read input values or submit credentials.
                if time.monotonic() - last_click > 4:
                    client.evaluate('''(() => {
                      if (!location.hostname.endsWith('mihoyo.com')) return false;
                      if ([...document.querySelectorAll('iframe')].some(f =>
                          f.src.includes('/login-platform/') && f.getBoundingClientRect().width)) return false;
                      const button=[...document.querySelectorAll('button,a')].find(b =>
                          b.innerText.trim()==='登录' && b.getBoundingClientRect().width>0);
                      if (button) { button.click(); return true; } return false;
                    })()''')
                    last_click = time.monotonic()
            except (requests.RequestException, websocket.WebSocketException, StopIteration, RuntimeError, OSError):
                if unavailable_since is None:
                    unavailable_since = time.monotonic()
                if time.monotonic() - unavailable_since > 8:
                    raise LoginError('官方登录窗口已关闭或连接已断开，本次未拉取数据。')
            finally:
                if client:
                    client.close()
            if time.monotonic() - last_notice > 30:
                self.log('仍在等待官方登录……验证码或扫码请在官方窗口完成。')
                last_notice = time.monotonic()
            time.sleep(1)
        raise LoginError('等待登录超时（10分钟），请重新双击启动。')

    def close(self):
        if self.profile is None:
            return
        session = requests.Session(); session.trust_env = False
        try:
            response = session.get(f'http://127.0.0.1:{self.port}/json/version', timeout=2)
            address = response.json().get('webSocketDebuggerUrl')
            if address:
                connection = websocket.create_connection(address,
                    origin=f'http://localhost:{self.port}', timeout=2,
                    http_no_proxy=['localhost', '127.0.0.1'])
                try:
                    connection.send(json.dumps({'id': 1, 'method': 'Browser.close'}))
                finally:
                    connection.close()
        except (requests.RequestException, websocket.WebSocketException, ValueError, OSError):
            pass
        finally:
            session.close()
        for _ in range(15):
            try:
                shutil.rmtree(self.profile)
                self.profile = None
                return
            except FileNotFoundError:
                self.profile = None
                return
            except OSError:
                time.sleep(.2)
        # The path is task-specific and contains no permanent browser profile.
        self.log('临时登录窗口已关闭；系统仍占用少量临时文件，可由系统临时文件清理处理。')

    def __enter__(self):
        try:
            self.start()
        except Exception:
            self.close()
            raise
        return self

    def __exit__(self, *_):
        self.close()
