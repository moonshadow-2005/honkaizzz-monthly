"""Export the signed-in user's ZZZ ledger through official read-only APIs.

Authentication stays in memory and comes from the dedicated local browser.
"""
import argparse
import csv
import hashlib
import json
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2] / '绝区零'
import requests
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from .ledger_common import API, api_get, browser_session, csv_write, save_json, sheet_write

TZ = ZoneInfo('Asia/Shanghai')
LEDGER = API + '/event/nap_ledger/'
SOURCE_NAMES = {
    'daily_activity_rewards': '日常活跃奖励',
    'growth_rewards': '成长奖励',
    'event_rewards': '活动奖励',
    'hollow_rewards': '迷宫诡域 & 零号空洞奖励',
    'shiyu_rewards': '式舆防卫战 & 危局强袭战奖励',
    'mail_rewards': '邮件奖励',
    'other_rewards': '其他奖励',
}
DETAIL_HEADERS = ['角色UID', '区服', '月份', '资源类型', '获得时间（北京时间）',
                  '获取途径', '数量', '记录ID', '原始时间戳', '资源类型代码', '途径代码']
SUMMARY_HEADERS = ['角色UID', '区服', '月份', '资源类型', '月报总量',
                   '明细加总', '接口明细条数', '已导出条数', '核对结果']

def run(args):
    started = datetime.now(TZ).isoformat(timespec='seconds')
    output_root = args.output.resolve()
    output = output_root / '02_月报明细'
    audit = output_root / '03_核对记录'
    if (audit / '月报完整性核对.json').exists():
        raise RuntimeError('此目录已有导出结果；请用 --output 新目录 保存下一次导出。')
    output.mkdir(parents=True, exist_ok=True)
    audit.mkdir(parents=True, exist_ok=True)
    (output / '按月明细').mkdir(exist_ok=True)
    session = browser_session(args.port)
    detail_rows, summary_rows, source_rows, checks = [], [], [], []
    raw = output / '原始接口数据'
    try:
        roles_response = api_get(session, API + '/binding/api/getUserGameRolesByCookie',
                                 {'game_biz': 'nap_cn'})
        roles = roles_response['data']['list']
        if args.uid:
            roles = [r for r in roles if str(r['game_uid']) == str(args.uid)]
        if not roles:
            raise RuntimeError('该登录账号没有匹配的绝区零角色。')
        save_json(raw / 'roles.json', roles_response)
        for role in roles:
            uid, region = role['game_uid'], role['region']
            base = {'uid': uid, 'region': region}
            latest = api_get(session, LEDGER + 'month_info', dict(base, month=''))
            months = latest['data']['optional_month']
            print(f"角色 {role['nickname']}：可查询月份 {', '.join(months)}", flush=True)
            for month in months:
                info = latest if month == latest['data']['data_month'] else api_get(
                    session, LEDGER + 'month_info', dict(base, month=month))
                if info['data']['data_month'] != month:
                    raise RuntimeError(f'请求月份 {month} 与实际返回月份不一致。')
                folder = raw / f'UID_{uid}' / f'{month[:4]}年{month[4:]}月'
                save_json(folder / 'month_info.json', info)
                for item in info['data']['month_data']['list']:
                    resource, name = item['data_type'], item['data_name']
                    page, total, records, seen = 1, None, [], set()
                    while total is None or len(records) < total:
                        body = api_get(session, LEDGER + 'month_detail',
                                       dict(base, month=month, type=resource,
                                            current_page=page, page_size=20))
                        data = body['data']
                        if data['data_month'] != month or data['current_page'] != page:
                            raise RuntimeError('接口返回了不匹配的月份或页码。')
                        resource_dir = {'PolychromesData': '菲林', 'MatserTapeData': '母带_加密与原装', 'BooponsData': '邦布券'}.get(resource, resource)
                        save_json(folder / resource_dir / f'page_{page:04d}.json', body)
                        if total is not None and total != int(data['total']):
                            raise RuntimeError('拉取期间明细条数发生变化，请重新运行。')
                        total = int(data['total'])
                        batch = data.get('list', [])
                        new_records = [r for r in batch if str(r['id']) not in seen]
                        if not new_records and len(records) < total:
                            raise RuntimeError(f'{month} {name} 分页提前结束。')
                        for record in new_records:
                            record_id = str(record['id'])
                            if record_id in seen:
                                raise RuntimeError('同页出现重复记录 ID。')
                            seen.add(record_id)
                            records.append(record)
                        page += 1
                        time.sleep(0.18)
                    summed = sum(int(r['num']) for r in records)
                    expected = int(item['count'])
                    passed = len(records) == total and summed == expected
                    summary_rows.append([uid, region, month, name, expected, summed,
                                         total, len(records), '通过' if passed else '不一致'])
                    checks.append({'uid': uid, 'month': month, 'type': resource,
                                   'expected_count': expected, 'detail_sum': summed,
                                   'api_total': total, 'exported_rows': len(records),
                                   'passed': passed})
                    for record in records:
                        ts = int(record['time'])
                        detail_rows.append([uid, region, month, name,
                                            datetime.fromtimestamp(ts, TZ).strftime('%Y-%m-%d %H:%M:%S'),
                                            SOURCE_NAMES.get(record['action'], record['action']),
                                            int(record['num']), str(record['id']), str(record['time']),
                                            resource, record['action']])
                    print(f'{month} {name}：{len(records)} 条，合计 {summed}，'
                          f'核对 {"通过" if passed else "不一致"}', flush=True)
                for item in info['data']['month_data'].get('income_components', []):
                    source_rows.append([uid, month, SOURCE_NAMES.get(item['action'], item['action']),
                                        int(item['num']), item['percent']])
    finally:
        session.cookies.clear()
        session.close()
    detail_rows.sort(key=lambda r: (r[0], r[2], r[4], r[9], r[7]), reverse=True)
    csv_write(output / '全部明细.csv', DETAIL_HEADERS, detail_rows)
    csv_write(output / '月度汇总.csv', SUMMARY_HEADERS, summary_rows)
    months = sorted({c['month'] for c in checks})
    for month in months:
        csv_write(output / '按月明细' / f'{month[:4]}年{month[4:]}月_明细.csv', DETAIL_HEADERS,
                  [r for r in detail_rows if r[2] == month])
    book = Workbook()
    book.remove(book.active)
    sheet_write(book, '月度汇总', SUMMARY_HEADERS, summary_rows)
    sheet_write(book, '全部明细', DETAIL_HEADERS, detail_rows)
    for month in months:
        sheet_write(book, f'{month}明细', DETAIL_HEADERS, [r for r in detail_rows if r[2] == month])
    sheet_write(book, '菲林来源汇总', ['角色UID', '月份', '获取途径', '菲林数量', '占比（%）'], source_rows)
    sheet_write(book, '导出说明', ['项目', '说明'], [
        ['开始时间', started], ['结束时间', datetime.now(TZ).isoformat(timespec='seconds')],
        ['时间口径', '明细时间均为北京时间（Asia/Shanghai，UTC+8）。'],
        ['数据范围', '官方接口 optional_month 返回的全部可查询月份、全部资源类型。'],
        ['加密母带与原装母带', '官方接口合并统计，保留官方合并名称。'],
        ['更新延迟', '官方页面说明统计约有 2 小时延迟。'],
        ['菲林口径', '官方页面说明不含充值获得菲林底片所兑换的菲林。'],
        ['认证', '只从专用官方网页登录窗口读取当前会话；导出文件不含 Cookie 或 Token。'],
        ['原始证据', '原始接口数据目录包含月报与所有分页的官方 JSON 响应。'],
    ])
    workbook = output / '绝区零_月报明细与汇总.xlsx'
    book.save(workbook)
    validation = {'started_at': started, 'completed_at': datetime.now(TZ).isoformat(timespec='seconds'),
                  'timezone': 'Asia/Shanghai', 'total_rows': len(detail_rows),
                  'checks': checks, 'all_passed': all(c['passed'] for c in checks),
                  'all_pages_fetched': all(c['api_total'] == c['exported_rows'] for c in checks)}
    save_json(audit / '月报完整性核对.json', validation)
    files = [p for folder in [output, audit] for p in sorted(folder.rglob('*')) if p.is_file()]
    hashes = {str(p.relative_to(output_root)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in files if p.name != 'SHA256.json'}
    save_json(audit / 'SHA256.json', hashes)
    archive_dir = output_root / '04_导出压缩包'
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive = archive_dir / f'绝区零_{months[0][:4]}年{months[0][4:]}-{months[-1][4:]}月_月报明细.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
        for folder in [output, audit]:
            for path in sorted(folder.rglob('*')):
                if path.is_file():
                    bundle.write(path, str(Path(output_root.name) / path.relative_to(output_root)))
    print(json.dumps({'rows': len(detail_rows), 'all_checks_passed': validation['all_passed'],
                      'xlsx': str(workbook), 'zip': str(archive)}, ensure_ascii=False), flush=True)
    if not validation['all_passed'] and not getattr(args, 'allow_summary_lag', False):
        raise RuntimeError('存在明细与月报汇总不一致，请查看核对结果；本次导出不可视为完整。')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=9229)
    parser.add_argument('--uid', help='只导出此登录账号下的指定角色')
    parser.add_argument('--allow-summary-lag', action='store_true', help='保存分页完整但汇总尚未同步的数据，由报告标注待核对')
    parser.add_argument('--output', type=Path, default=ROOT, help='本次导出根目录；自动创建月报明细和核对记录子目录')
    arguments = parser.parse_args()
    try:
        run(arguments)
    except Exception as error:
        # Do not include request headers, response cookies, or token values in logs.
        print(f'导出未完成：{error}', file=sys.stderr)
        sys.exit(1)
