"""Shared local-session and ledger export helpers for both games."""
import csv
import json
import time
from pathlib import Path
from urllib.parse import unquote
import requests
from openpyxl.styles import Font, PatternFill
from .cdp_client import CDP
API = 'https://api-takumi.mihoyo.com'

def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def browser_session(port):
    client = CDP(port)
    try:
        cookies = client.call('Network.getCookies', {'urls': [API + '/']})['cookies']
    finally:
        client.close()
    if not any(c['name'] in ('cookie_token_v2', 'cookie_token', 'ltoken_v2', 'ltoken')
               for c in cookies):
        raise RuntimeError('请先在独立浏览器窗口完成官方登录。')
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36 '
                      '(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36',
        'Origin': 'https://act.mihoyo.com',
        'Referer': 'https://act.mihoyo.com/app/mihoyo-zzz-game-record/m.html?bbs=1',
        'x-rpc-language': 'zh-cn', 'x-rpc-lang': 'zh-cn', 'x-rpc-platform': '5',
        'x-rpc-page': 'v3.0.19_/zzz/notebook',
    })
    for cookie in cookies:
        session.cookies.set(cookie['name'], cookie['value'], domain=cookie['domain'],
                            path=cookie.get('path', '/'))
        if cookie['name'] == 'DEVICEFP':
            session.headers['x-rpc-device_fp'] = unquote(cookie['value'])
        elif cookie['name'] == '_MHYUUID':
            session.headers['x-rpc-device_id'] = unquote(cookie['value'])
    return session


def api_get(session, url, params):
    # Retry transport failures only; login and verification failures need the user.
    for attempt in range(3):
        try:
            response = session.get(url, params=params, timeout=25)
            response.raise_for_status()
            body = response.json()
            break
        except (requests.RequestException, ValueError):
            if attempt == 2:
                raise RuntimeError('网络请求失败，请检查网络后重试。') from None
            time.sleep(attempt + 1)
    if body.get('retcode') != 0:
        raise RuntimeError(f"官方接口返回 {body.get('retcode')}: {body.get('message', '')}；"
                           '请在官方页面检查登录或验证提示。')
    return body


def csv_write(path, headers, rows):
    with path.open('w', newline='', encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        for row in rows:
            # Keep externally supplied text from becoming spreadsheet formulas.
            writer.writerow(["'" + v if isinstance(v, str) and v.startswith(('=', '+', '-', '@'))
                             else v for v in row])


def sheet_write(book, title, headers, rows):
    sheet = book.create_sheet(title)
    sheet.append(headers)
    for row in rows:
        sheet.append(row)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = 's'
    sheet.freeze_panes = 'A2'
    sheet.auto_filter.ref = sheet.dimensions
    for cell in sheet[1]:
        cell.fill = PatternFill('solid', fgColor='243047')
        cell.font = Font(color='FFFFFF', bold=True)
    for column in sheet.columns:
        width = max(len(str(cell.value or '')) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = min(48, max(16, width * 1.6))
    return sheet
