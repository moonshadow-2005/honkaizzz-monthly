"""Double-click entry point: official login, export, validate, generate PDF."""
import argparse
import contextlib
from datetime import datetime
import json
import os
from pathlib import Path
import sys


def configure_console():
    for stream in [sys.stdout, sys.stderr]:
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')


def self_check():
    import requests, websocket, openpyxl, reportlab, pypdf
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from zoneinfo import ZoneInfo
    from . import rewards_calendar
    assert ZoneInfo('Asia/Shanghai')
    font = rewards_calendar.font_path()
    pdfmetrics.registerFont(TTFont('PortableSelfCheck', str(font), subfontIndex=0))
    assert pdfmetrics.stringWidth('崩铁与绝区零', 'PortableSelfCheck', 12) > 0
    return {'python': sys.version.split()[0], 'platform': sys.platform,
            'font': font.name, 'dependencies': 'ok'}


def main():
    configure_console()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-root', type=Path)
    parser.add_argument('--self-check', action='store_true')
    parser.add_argument('--check-login-window', action='store_true')
    parser.add_argument('--headless', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    app_root = Path(__file__).resolve().parent
    output_root = args.output_root or Path.cwd() / '报告输出'
    if args.self_check:
        print(json.dumps(self_check(), ensure_ascii=False)); return 0
    from .browser_login import OfficialLogin, LoginError
    from .pipeline import run_pipeline
    output_root.mkdir(parents=True, exist_ok=True)
    log_path = output_root / f"运行日志_{datetime.now():%Y%m%d_%H%M%S}.txt"
    with log_path.open('w', encoding='utf-8') as log_file:
        def log(message):
            print(message, flush=True)
            log_file.write(str(message)+'\n'); log_file.flush()
        try:
            self_check()
            log('米游社月报工具：崩铁 / 绝区零')
            log('正在打开米哈游通行证官方登录页……')
            with OfficialLogin(log=log, headless=args.headless) as login:
                if args.check_login_window:
                    log(f'LOGIN_WINDOW_READY port={login.port}')
                    return 0
                port = login.wait()
                directory, result = run_pipeline(port, output_root, app_root, log=log)
            log(f'保存位置：{directory}')
            if result['combined_pdf']:
                log('完成。现在打开合并报告。')
                if os.name == 'nt':
                    try:
                        os.startfile(str(directory / result['combined_pdf']))
                    except OSError:
                        log('系统未能自动打开PDF，请进入上面的保存目录查看。')
                return 0 if not result['errors'] else 2
            log('未生成报告；已取得的数据及核对说明保存在本次目录。')
            return 2
        except KeyboardInterrupt:
            log('已取消本次运行。'); return 130
        except (LoginError, RuntimeError, OSError, ValueError) as error:
            log(f'本次未完成：{error}')
            log('请检查网络和官方登录状态后重新双击启动。已保存的历史结果不会覆盖。')
            return 1


if __name__ == '__main__':
    sys.exit(main())
