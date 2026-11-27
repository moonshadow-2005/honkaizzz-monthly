"""Synthetic ledger data; no real account, record ID, or cookie."""
import calendar
from collections import Counter
import csv
from datetime import date, datetime, timedelta
import json
from pathlib import Path

from ledger_tool.rewards_calendar import CONFIG

HEADERS = ['角色UID', '区服', '月份', '资源类型', '获得时间（北京时间）', '获取途径', '数量', '途径代码']


def make_ledger(base, game, uid=None, lag=False, empty_days=False):
    base = Path(base)
    uid = uid or ('100000001' if game == '崩铁' else '200000001')
    config = CONFIG[game]
    rows = []

    def add(dt, action, amount):
        rows.append(dict(zip(HEADERS, [uid, 'prod_gf_cn', dt.strftime('%Y%m'), config['currency'],
            dt.strftime('%Y-%m-%d %H:%M:%S'), action, amount, action])))

    current = date(2025, 12, 1)
    while current <= date(2026, 1, 31):
        dt = datetime.combine(current, datetime.min.time()).replace(hour=12)
        if not empty_days:
            add(dt, config['login_action'], 90)
            amounts = list(config['daily_parts'])
            if game == '崩铁' and current == date(2025, 12, 5):
                amounts = []
            if game == '绝区零' and current == date(2026, 1, 6):
                amounts.remove(20)
            for amount in amounts:
                add(dt, config['daily_action'], amount)
        if current.weekday() == 0 and not empty_days:
            parts = list(config['weekly_parts'])
            if game == '绝区零' and current == date(2026, 1, 5):
                parts.remove(40)
            for amount in parts:
                add(dt + timedelta(hours=1), config['weekly_sources'][amount], amount)
        current += timedelta(days=1)
    if game == '绝区零':
        # Same amount in the wrong category must not fill a weekly missing part.
        add(datetime(2026, 1, 5, 15), 'mail_rewards', 40)
        add(datetime(2026, 1, 5, 16), 'daily_activity_rewards', 160)
    if empty_days:
        add(datetime(2025, 12, 2, 12), 'event_rewards', 1)
        add(datetime(2026, 1, 2, 12), 'event_rewards', 1)
    data = base / '02_月报明细'; audit = base / '03_核对记录'
    data.mkdir(parents=True); audit.mkdir(parents=True)
    with (data / '全部明细.csv').open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=HEADERS); writer.writeheader(); writer.writerows(rows)
    role = {'game_uid': uid, 'nickname': '测试角色', 'region': 'prod_gf_cn'}
    raw = data / '原始接口数据'; raw.mkdir()
    (raw / 'roles.json').write_text(json.dumps({'data': {'list': [role]}}, ensure_ascii=False), encoding='utf-8')
    checks = []
    for month in ['202512', '202601']:
        selected = [row for row in rows if row['月份'] == month]
        total = sum(int(row['数量']) for row in selected)
        difference = 20 if lag and month == '202601' else 0
        checks.append({'uid': uid, 'month': month, 'type': 'PolychromesData' if game == '绝区零' else 1,
                       'api_total': len(selected), 'exported_rows': len(selected),
                       'expected_count': total+difference, 'detail_sum': total, 'passed': not difference})
        groups = Counter()
        for row in selected:
            groups[row['途径代码']] += int(row['数量'])
        if difference:
            groups[config['daily_action']] += difference
        folder = raw / f'UID_{uid}' / f'{month[:4]}年{month[4:]}月'; folder.mkdir(parents=True)
        info = {'data': {'data_month': month, 'month_data': {'income_components': [
            {'action': action, 'num': value} for action, value in groups.items()]}}}
        (folder / 'month_info.json').write_text(json.dumps(info), encoding='utf-8')
    check = {'all_passed': not lag, 'all_pages_fetched': True, 'total_rows': len(rows),
             'completed_at': '2026-02-02T03:00:00+08:00', 'checks': checks}
    (audit / '月报完整性核对.json').write_text(json.dumps(check), encoding='utf-8')
    return check
