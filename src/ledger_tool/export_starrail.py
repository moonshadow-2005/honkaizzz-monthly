"""Read the signed-in user's official Star Rail ledger without saving auth."""
import argparse
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2] / '崩铁'
from .ledger_common import API, api_get, browser_session, csv_write, save_json, sheet_write
from openpyxl import Workbook
TZ = ZoneInfo('Asia/Shanghai')
HEADERS = ['角色UID', '区服', '月份', '资源类型', '获得时间（北京时间）', '获取途径',
           '数量', '途径代码', '接口页码', '页内行号']


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT, help='本次导出根目录；自动创建月报明细和核对记录子目录')
    parser.add_argument('--port', type=int, default=9229)
    parser.add_argument('--uid', help='只导出此登录账号下的指定角色')
    parser.add_argument('--allow-summary-lag', action='store_true')
    args = parser.parse_args()
    output_root = args.output.resolve()
    out = output_root / '02_月报明细'
    audit = output_root / '03_核对记录'
    if (audit / '月报完整性核对.json').exists():
        raise RuntimeError('目录已有导出结果，请用 --output 指定新目录。')
    raw = out / '原始接口数据'
    out.mkdir(parents=True, exist_ok=True)
    audit.mkdir(parents=True, exist_ok=True)
    (out / '按月明细').mkdir(exist_ok=True)
    started = datetime.now(TZ).isoformat(timespec='seconds')
    session = browser_session(args.port)
    rows, checks, summary = [], [], []
    try:
        roles_response = api_get(session, API + '/binding/api/getUserGameRolesByCookie', {'game_biz': 'hkrpg_cn'})
        roles = roles_response['data']['list']
        if args.uid:
            roles = [role for role in roles if str(role['game_uid']) == str(args.uid)]
        if not roles:
            raise RuntimeError('登录账号未绑定崩铁角色。')
        save_json(raw / 'roles.json', roles_response)
        for role in roles:
            uid, region = role['game_uid'], role['region']
            base = {'uid': uid, 'region': region}
            latest = api_get(session, API + '/event/srledger/month_info', dict(base, month=''))
            months = latest['data']['optional_month']
            print(f"{role['nickname']}：可查询月份 {', '.join(months)}", flush=True)
            for month in months:
                info = latest if month == latest['data']['data_month'] else api_get(
                    session, API + '/event/srledger/month_info', dict(base, month=month))
                assert info['data']['data_month'] == month
                folder = raw / f'UID_{uid}' / f'{month[:4]}年{month[4:]}月'
                save_json(folder / 'month_info.json', info)
                for resource, name, count_key in [(1, '星琼', 'current_hcoin'), (2, '星轨通票＆星轨专票', 'current_rails_pass')]:
                    page, total, records = 1, None, []
                    last_time = None
                    while total is None or len(records) < total:
                        response = api_get(session, API + '/event/srledger/month_detail',
                                           dict(base, month=month, type=resource, current_page=page, page_size=20))
                        data = response['data']
                        assert data['data_month'] == month and data['current_page'] == page
                        resource_dir = {1: '星琼', 2: '通票与专票'}[resource]
                        save_json(folder / resource_dir / f'page_{page:04d}.json', response)
                        if total is not None and total != int(data['total']):
                            raise RuntimeError('拉取期间明细条数发生变化，请重新导出。')
                        total = int(data['total'])
                        batch = data.get('list', [])
                        if not batch and len(records) < total:
                            raise RuntimeError('分页提前结束，数据不完整。')
                        # Equal time/action/amount rows are legitimate separate rewards.
                        # This API has no record IDs; preserve every row without deduplication.
                        for row_index, record in enumerate(batch, 1):
                            dt = datetime.strptime(record['time'], '%Y-%m-%d %H:%M:%S')
                            if last_time is not None and dt > last_time:
                                raise RuntimeError('分页时间顺序不连续。')
                            last_time = dt
                            records.append(record)
                            rows.append([uid, region, month, name, record['time'], record['action_name'],
                                         int(record['num']), record['action'], page, row_index])
                        page += 1
                        time.sleep(.15)
                    summed = sum(int(r['num']) for r in records)
                    expected = int(info['data']['month_data'][count_key])
                    passed = len(records) == total and summed == expected
                    checks.append({'uid': uid, 'month': month, 'type': resource, 'resource': name,
                                   'api_total': total, 'exported_rows': len(records), 'expected_count': expected,
                                   'detail_sum': summed, 'passed': passed})
                    summary.append([uid, month, name, expected, summed, total, len(records), '通过' if passed else '不一致'])
                    print(f'{month} {name}：{len(records)} 条，合计 {summed}，核对 {"通过" if passed else "不一致"}', flush=True)
    finally:
        session.cookies.clear()
        session.close()
    rows.sort(key=lambda r: (r[0], r[2], r[4]), reverse=True)
    csv_write(out / '全部明细.csv', HEADERS, rows)
    for month in sorted({r[2] for r in rows}):
        csv_write(out / '按月明细' / f'{month[:4]}年{month[4:]}月_明细.csv', HEADERS, [r for r in rows if r[2] == month])
    summary_headers = ['角色UID', '月份', '资源', '月报总量', '明细加总', '接口条数', '导出条数', '核对结果']
    csv_write(out / '月度汇总.csv', summary_headers, summary)
    book = Workbook(); book.remove(book.active)
    sheet_write(book, '月度汇总', summary_headers, summary)
    sheet_write(book, '全部明细', HEADERS, rows)
    book.save(out / '崩铁_月报明细与汇总.xlsx')
    result = {'started_at': started, 'completed_at': datetime.now(TZ).isoformat(timespec='seconds'),
              'timezone': 'Asia/Shanghai', 'total_rows': len(rows), 'all_passed': all(c['passed'] for c in checks),
              'checks': checks,
              'all_pages_fetched': all(c['api_total'] == c['exported_rows'] for c in checks)}
    save_json(audit / '月报完整性核对.json', result)
    if not result['all_passed'] and not args.allow_summary_lag:
        raise RuntimeError('明细与月报总量未全部匹配，不能视为完整导出。')
    print(json.dumps({'rows': len(rows), 'all_passed': result['all_passed'], 'output': str(out)}, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    main()
