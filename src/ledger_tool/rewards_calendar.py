"""Build reproducible daily and Monday-reset weekly reward calendars."""
import calendar
import csv
import hashlib
import io
import json
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A3
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Paragraph, Table, TableStyle
from pypdf import PdfReader, PdfWriter

ROOT = Path(__file__).resolve().parents[2]
TZ = ZoneInfo('Asia/Shanghai')
FONT = 'DailyWeeklyCJK'
PALETTE = {
    'complete': ('E6F3EB', '246844'),
    'missing_login': ('FFF0D6', '8B5812'),
    'missing_daily': ('FFE8E2', 'A6402C'),
    'missing_both': ('F0E5F8', '74418F'),
    'missing': ('FFE8E2', 'A6402C'),
    'pending': ('FFF3CA', '7C6314'),
    'pending_sync': ('FFF3CA', '7C6314'),
    'boundary': ('E6EDF7', '47658D'),
    'future': ('EDF0F4', '667080'),
}
CONFIG = {
    '崩铁': {
        'currency': '星琼', 'login_label': '补给', 'daily_label': '实训',
        'login_action': 'v20230302_day_train_depot',
        'daily_action': 'v20230302_day_active_reward', 'daily_parts': [10, 10, 10, 15, 15],
        'weekly_sources': {120: 'v20260422_periodic_reward', 105: 'v20260422_periodic_reward'},
        'weekly_parts': [120, 105],
        'weekly_rule': '120＋105＝225', 'weekly_target': 225,
    },
    '绝区零': {
        'currency': '菲林', 'login_label': '登录', 'daily_label': '活跃',
        'login_action': 'daily_activity_rewards', 'daily_action': 'daily_activity_rewards',
        'daily_parts': [10, 10, 20, 20],
        'weekly_sources': {40: 'hollow_rewards', 15: 'daily_activity_rewards'},
        'weekly_parts': [40, 40, 40, 40, 15, 15, 15, 15],
        'weekly_rule': '40×4＋15×4＝220', 'weekly_target': 220,
    },
}


def monday_for(day):
    return day - timedelta(days=day.weekday())


def part_check(records, expected):
    counts = Counter(int(row['数量']) for row in records)
    needed = Counter(expected)
    observed = sum(amount * min(counts[amount], count) for amount, count in needed.items())
    missing = [amount for amount, count in needed.items() for _ in range(max(0, count-counts[amount]))]
    return counts, observed, missing


def font_path():
    path = Path(__file__).resolve().parent / 'assets/fonts/wqy-zenhei.ttc'
    if not path.is_file():
        raise RuntimeError('中文字体资源缺失，请重新完整解压便携包。')
    return path


def build_game_data(game, base=None, allow_incomplete=False):
    base = Path(base) if base else ROOT / game
    config = CONFIG[game]
    source = base / '02_月报明细/全部明细.csv'
    check = json.loads((base / '03_核对记录/月报完整性核对.json').read_text(encoding='utf-8'))
    if not check['all_passed'] and not allow_incomplete:
        raise RuntimeError('汇总与明细未同步；请使用一键入口生成带待核对标注的报告。')
    if not all(c['api_total'] == c['exported_rows'] for c in check['checks']):
        raise RuntimeError('明细分页不完整，不能生成日历判断。')
    snapshot = datetime.fromisoformat(check['completed_at'])
    with source.open(encoding='utf-8-sig', newline='') as stream:
        rows = list(csv.DictReader(stream))
    assert len(rows) == check['total_rows']
    roles = json.loads((base / '02_月报明细/原始接口数据/roles.json').read_text(encoding='utf-8'))['data']['list']
    checked_uids = {str(item['uid']) for item in check['checks']}
    roles = [role for role in roles if str(role['game_uid']) in checked_uids]
    if len(roles) != 1:
        raise RuntimeError('当前合并日历需要一个明确角色。')
    role = roles[0]
    raw_months = sorted({item['month'] for item in check['checks']
                         if str(item['uid']) == str(role['game_uid'])})
    months = [f'{value[:4]}-{value[4:]}' for value in raw_months]
    data_start = datetime.strptime(raw_months[0] + '01', '%Y%m%d').replace(tzinfo=TZ)
    # Monthly totals and detailed pages can be published at different times.
    # A missing reward is provisional while its source category is out of sync.
    category_lag = defaultdict(set)
    failed_months = {c['month'] for c in check['checks'] if not c['passed']}
    for item in check['checks']:
        currency_check = item.get('type') == (1 if game == '崩铁' else 'PolychromesData')
        if currency_check and not item['passed']:
            category_lag[item['month']].add('*')
    if game == '绝区零':
        for raw_month in raw_months:
            info_path = base / '02_月报明细/原始接口数据' / f"UID_{role['game_uid']}" / f'{raw_month[:4]}年{raw_month[4:]}月' / 'month_info.json'
            if not info_path.is_file():
                continue
            info = json.loads(info_path.read_text(encoding='utf-8'))['data']
            groups = info.get('month_data', {}).get('income_components', [])
            if not groups:
                continue
            actual = Counter()
            for row in rows:
                if row['月份'] == raw_month and row['资源类型'] == config['currency']:
                    actual[row['途径代码']] += int(row['数量'])
            category_lag[raw_month].discard('*')
            for group in groups:
                if actual[group['action']] != int(group['num']):
                    category_lag[raw_month].add(group['action'])

    def reliable(actions, start, end):
        for month_key, unsynced in category_lag.items():
            year, number = int(month_key[:4]), int(month_key[4:])
            interval_start = datetime(year, number, 1, tzinfo=TZ)
            interval_end = datetime(year+int(number == 12), number % 12+1, 1, tzinfo=TZ)
            if interval_start < end and interval_end > start and ('*' in unsynced or actions & unsynced):
                return False
        return True
    by_day = defaultdict(list)
    weekly_rows = defaultdict(list)
    for original in rows:
        if original['角色UID'] != str(role['game_uid']) or original['资源类型'] != config['currency']:
            continue
        record = dict(original)
        dt = datetime.strptime(record['获得时间（北京时间）'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ)
        assert dt <= snapshot
        game_day = (dt - timedelta(hours=4)).date()
        by_day[game_day].append(record)
        if config['weekly_sources'].get(int(record['数量'])) == record['途径代码']:
            weekly_rows[monday_for(game_day)].append(record)
    days = []
    for month in months:
        year, number = map(int, month.split('-'))
        for day_number in range(1, calendar.monthrange(year, number)[1] + 1):
            actual = date(year, number, day_number)
            records = sorted(by_day[actual], key=lambda row: row['获得时间（北京时间）'])
            login_records = [r for r in records if r['途径代码'] == config['login_action'] and int(r['数量']) == 90]
            daily_records = [r for r in records if r['途径代码'] == config['daily_action']
                             and int(r['数量']) in set(config['daily_parts'])]
            counts, observed, missing = part_check(daily_records, config['daily_parts'])
            login_complete = bool(login_records)
            daily_complete = not missing
            start = datetime.combine(actual, time(4), TZ)
            if start > snapshot:
                status = 'future'
            elif login_complete and daily_complete:
                status = 'complete'
            elif start + timedelta(days=1, hours=2) > snapshot:
                status = 'pending'
            elif not reliable(({config['login_action']} if not login_complete else set()) |
                              ({config['daily_action']} if not daily_complete else set()),
                              start, start+timedelta(days=1)):
                status = 'pending_sync'
            elif not login_complete and not daily_complete:
                status = 'missing_both'
            elif not login_complete:
                status = 'missing_login'
            else:
                status = 'missing_daily'
            days.append({
                'date': actual.isoformat(), 'status': status,
                'login_complete': login_complete, 'daily_complete': daily_complete,
                'daily_observed': observed, 'missing_parts': missing,
                'missing_amount': (0 if login_complete else 90) + sum(missing),
                'window_start': start.isoformat(), 'window_end': (start+timedelta(days=1)).isoformat(),
                'records': login_records + daily_records,
            })
    visible_mondays = set()
    for month in months:
        year, number = map(int, month.split('-'))
        for week in calendar.Calendar(firstweekday=0).monthdatescalendar(year, number):
            visible_mondays.add(week[0])
    weeks = []
    for monday in sorted(visible_mondays):
        start = datetime.combine(monday, time(4), TZ)
        end = start + timedelta(days=7)
        records = sorted(weekly_rows[monday], key=lambda row: row['获得时间（北京时间）'])
        counts, observed, missing = part_check(records, config['weekly_parts'])
        if start > snapshot:
            status = 'future'
        elif not missing:
            status = 'complete'
        elif start < data_start:
            status = 'boundary'
        elif end + timedelta(hours=2) > snapshot:
            status = 'pending'
        elif not reliable({config['weekly_sources'][amount] for amount in missing}, start, end):
            status = 'pending_sync'
        else:
            status = 'missing'
        actual_total = sum(int(row['数量']) for row in records)
        weeks.append({
            'week_start': monday.isoformat(), 'week_last_day': (monday+timedelta(days=6)).isoformat(),
            'window_start': start.isoformat(), 'window_end': end.isoformat(),
            'status': status, 'counts': dict(counts), 'observed': observed,
            'target': config['weekly_target'], 'actual_total': actual_total,
            'extra_amount': actual_total-observed, 'missing_parts': missing,
            'missing_amount': sum(missing), 'owner_month': monday.strftime('%Y-%m'),
            'records': records,
        })
    return {
        'game': game, 'role': role, 'snapshot': snapshot.isoformat(), 'months': months,
        'daily_reset': '04:00 Asia/Shanghai', 'weekly_reset': 'Monday 04:00 Asia/Shanghai',
        'data_start': data_start.isoformat(), 'delay_hours': 2,
        'weekly_rule': config['weekly_rule'],
        'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
        'all_summary_checks_passed': check['all_passed'],
        'unsynced_months': sorted(failed_months),
        'unsynced_categories': {key: sorted(values) for key, values in category_lag.items() if values},
        'days': days, 'weeks': weeks,
    }


def short_range(week):
    start = date.fromisoformat(week['week_start'])
    end = date.fromisoformat(week['week_last_day'])
    return f'{start.month}/{start.day}—{end.month}/{end.day}'


def week_description(week, config):
    counts = {int(key): value for key, value in week['counts'].items()}
    if config['weekly_target'] == 220:
        return f"空洞40×{counts.get(40,0)}；15×{counts.get(15,0)}"
    return f"120×{counts.get(120,0)}；105×{counts.get(105,0)}"


def missing_description(parts):
    counts = Counter(parts)
    return '＋'.join(str(value) if count == 1 else f'{value}×{count}' for value, count in counts.items())


def render_month(data, month, destination):
    game = data['game']
    config = CONFIG[game]
    year, number = map(int, month.split('-'))
    snapshot = datetime.fromisoformat(data['snapshot'])
    day_map = {int(day['date'][-2:]): day for day in data['days'] if day['date'].startswith(month)}
    week_map = {week['week_start']: week for week in data['weeks']}
    daily_missing = [day for day in day_map.values() if day['status'].startswith('missing')]
    weekly_missing = [week for week in data['weeks'] if week['owner_month'] == month and week['status'] == 'missing']
    calendar_weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year,number)
    detail_count = len(daily_missing) + len(weekly_missing)
    estimated_bottom = 716-23-len(calendar_weeks)*56-22-12-23-detail_count*26
    dense = estimated_bottom < 145
    page_size = A3 if dense else A4
    c = canvas.Canvas(str(destination), pagesize=page_size)
    c.setTitle(f'{game} {year}年{number}月日常与周常领取日历')
    c.setAuthor('月报本地明细核对')
    width, height = page_size
    shift = height-A4[1]
    margin = 30
    content_w = width - margin * 2
    weekly_w = 116
    day_w = (content_w-weekly_w)/7
    ink, muted = colors.HexColor('#192E45'), colors.HexColor('#596B7E')

    def text(x, y, value, size=8.2, color=ink, max_width=None):
        if max_width:
            while pdfmetrics.stringWidth(value, FONT, size) > max_width and size > 6.6:
                size -= .1
            if pdfmetrics.stringWidth(value, FONT, size) > max_width + .2:
                raise RuntimeError(f'文字过长：{value}')
        c.setFont(FONT, size)
        c.setFillColor(color)
        c.drawString(x, y, value)

    pending_month = month.replace('-','') in data.get('unsynced_months', [])
    badge = '（汇总待同步）' if pending_month else ''
    text(margin, 800+shift, f'{game} · {year} 年 {number} 月领取日历{badge}', 20, max_width=content_w)
    text(margin, 780+shift, '日常：每日 04:00 换日；周常：周一 04:00 更新（均为北京时间）。', 9, muted)
    snapshot_label = f'{snapshot.year:04d}年{snapshot.month:02d}月{snapshot.day:02d}日 {snapshot:%H:%M}'
    text(margin, 764+shift, f'数据截至 {snapshot_label}；本页右侧按完整周检查，含跨月领取记录。', 8.3, muted)
    text(margin, 749+shift, f"日常：{config['login_label']}90＋{config['daily_label']}60；周常：{config['weekly_rule']} {config['currency']}。", 8.5)
    legends = [('complete','已完成'),('missing','记录缺项'),('missing_both','两项均缺'),('pending','未结/待同步'),('boundary','边界待核对'),('future','未到日期')]
    for index, (key,label) in enumerate(legends):
        x = margin + index * 89
        c.setFillColor(colors.HexColor('#'+PALETTE[key][0]))
        c.roundRect(x, 730+shift, 9, 9, 2, stroke=0, fill=1)
        text(x+13, 731+shift, label, 8)

    top, header_h, row_h = 716+shift, 23, 56
    c.setFillColor(colors.HexColor('#253C55'))
    c.roundRect(margin, top-header_h, content_w, header_h, 4, stroke=0, fill=1)
    c.setFont(FONT,8.5); c.setFillColor(colors.white)
    for column,label in enumerate(['一','二','三','四','五','六','日']):
        c.drawCentredString(margin+(column+.5)*day_w,top-15,'星期'+label)
    c.drawCentredString(margin+7*day_w+weekly_w/2,top-15,f"本周周常（{config['weekly_target']}）")
    calendar_weeks = calendar.Calendar(firstweekday=0).monthdatescalendar(year,number)
    for row, week_days in enumerate(calendar_weeks):
        y = top-header_h-(row+1)*row_h+2
        for column, actual_date in enumerate(week_days):
            if actual_date.month != number:
                continue
            day = day_map[actual_date.day]
            x = margin+column*day_w+1.5
            fill, fore = PALETTE[day['status']]
            c.setFillColor(colors.HexColor('#'+fill))
            c.roundRect(x,y,day_w-3,row_h-4,3,stroke=0,fill=1)
            text(x+4,y+37,str(actual_date.day),11,colors.HexColor('#'+fore))
            if day['status']=='future':
                text(x+4,y+17,'未到日期',7,muted)
                continue
            login = config['login_label']+'90 '+('已领' if day['login_complete'] else '未检出')
            if day['status'] in ['pending','pending_sync']:
                active = (f"{config['daily_label']}{day['daily_observed']}待同步" if day['status']=='pending_sync'
                          else f"{config['daily_label']}{day['daily_observed']}/60待定")
            elif day['daily_complete']:
                active = config['daily_label']+'60已领满'
            else:
                active = f"{config['daily_label']}{day['daily_observed']}/60缺{60-day['daily_observed']}"
            text(x+4,y+22,login,7, max_width=day_w-11)
            text(x+4,y+9,active,7,colors.HexColor('#'+fore),max_width=day_w-11)
        week = week_map[week_days[0].isoformat()]
        x = margin+7*day_w+2
        fill, fore = PALETTE[week['status']]
        fore = colors.HexColor('#'+fore)
        c.setFillColor(colors.HexColor('#'+fill))
        c.roundRect(x,y,weekly_w-4,row_h-4,3,stroke=0,fill=1)
        text(x+6,y+39,short_range(week),8.2,fore)
        if week['status']=='future':
            lines=['本周尚未开始']
        else:
            if week['status']=='complete':headline=f"已领满 {week['target']}"
            elif week['status']=='missing':headline=f"已检出{week['observed']}，缺{week['missing_amount']}"
            elif week['status']=='boundary':headline=f"已检出{week['observed']}；边界待核对"
            elif week['status']=='pending_sync':headline=f"记录{week['observed']}，同步待核"
            else:headline=f"进行中 {week['observed']}/{week['target']}"
            lines=[headline,week_description(week,config)]
            if week['extra_amount']:
                lines.append(f"实收{week['actual_total']}（另{week['extra_amount']}）")
            elif week['status']=='boundary':
                lines.append('含8/31，数据未完整覆盖')
            elif week['status']=='pending':
                lines.append('本周未结束，暂不判缺')
            elif week['status']=='pending_sync':
                lines.append('汇总与明细尚未同步')
        for index,line in enumerate(lines):
            text(x+6,y+27-index*11,line,7.3,fore,max_width=weekly_w-16)

    grid_bottom = top-header_h-len(calendar_weeks)*row_h
    title_y = grid_bottom-22
    detail_rows=[]
    for day in daily_missing:
        bits=[]
        if not day['login_complete']:bits.append(config['login_label']+'90')
        if day['missing_parts']:
            parts=missing_description(day['missing_parts'])
            suffix='＝'+str(sum(day['missing_parts'])) if len(day['missing_parts'])>1 else ''
            bits.append(config['daily_label']+'缺'+parts+suffix)
        detail_rows.append(['日常',f"{number}/{int(day['date'][-2:])}",'；'.join(bits),str(day['missing_amount'])])
    for week in weekly_missing:
        detail_rows.append(['周常',short_range(week),'缺'+missing_description(week['missing_parts']),str(week['missing_amount'])])
    text(margin,title_y,'本月已确认缺项（周常按周一所在月份归属）',11)
    if detail_rows:
        available=title_y-12-130-23
        table_row_h=min(26,max(14,int(available/len(detail_rows)))) if dense else 26
        compact=table_row_h<22
        style=ParagraphStyle('detail',fontName=FONT,fontSize=7.2 if compact else 8.1,
                             leading=9 if compact else 12,textColor=ink)
        header_style=ParagraphStyle('head',parent=style,textColor=colors.white)
        table_rows=[[Paragraph(value,header_style) for value in ['类型','日期 / 周期','缺少的具体奖励',f"缺少{config['currency']}"]]]
        table_rows += [[Paragraph(value,style) for value in row] for row in detail_rows]
        table=Table(table_rows,colWidths=[40,93,content_w-203,70],rowHeights=[23]+[table_row_h]*len(detail_rows))
        table.setStyle(TableStyle([
            ('BACKGROUND',(0,0),(-1,0),colors.HexColor('#253C55')),
            ('ROWBACKGROUNDS',(0,1),(-1,-1),[colors.HexColor('#F5F7FA'),colors.white]),
            ('VALIGN',(0,0),(-1,-1),'MIDDLE'),
            ('LEFTPADDING',(0,0),(-1,-1),7),('RIGHTPADDING',(0,0),(-1,-1),6),
            ('TOPPADDING',(0,0),(-1,-1),1 if compact else 3),
            ('BOTTOMPADDING',(0,0),(-1,-1),1 if compact else 3),
            ('LINEBELOW',(0,1),(-1,-1),.35,colors.HexColor('#DCE3EB')),
        ]))
        _, table_h=table.wrap(content_w,700)
        table_bottom=title_y-12-table_h
        if table_bottom<(110 if dense else 145):
            raise RuntimeError('缺项表超出单页空间，需要调整排版。')
        table.drawOn(c,margin,table_bottom)
        cursor=table_bottom-18
        daily_total=sum(day['missing_amount'] for day in daily_missing)
        weekly_total=sum(week['missing_amount'] for week in weekly_missing)
        text(margin,cursor,f"日常缺 {daily_total}，周常缺 {weekly_total}；合计 {daily_total+weekly_total} {config['currency']}。",9)
    else:
        cursor=title_y-20
        message='未确认缺项；黄色日期仍待接口明细同步。' if pending_month else '日常及本月开始的周常，均无已确认缺项。'
        text(margin,cursor,message,9,colors.HexColor('#246844'))
    notes=[
        '周常按金额分项核对；同一周额外领取的金额单独展示，不抵扣其他周。',
        '跨月周在相邻月份右列重复展示，但缺项仅按该周周一所属月份统计一次。',
        '未结束或仍在约2小时统计延迟内的缺项仅待确认；缺少记录不等同已核实未完成。',
    ]
    if game=='绝区零':
        notes[0]='零号空洞160＝40×4，仅识别空洞奖励；周纪60＝15×4，仅识别日常活跃奖励。'
    if pending_month:
        notes[2]='汇总与明细仍有差额；受影响类别的未检出奖励仅标同步待核，不直接判缺。'
    boundary=[week for week in data['weeks'] if week['status']=='boundary' and week['week_start']==calendar_weeks[0][0].isoformat()]
    if boundary:notes.append('起点之前已开始的周，数据未完整覆盖，未检出部分暂不计为确认缺领。')
    for index,note in enumerate(notes):text(margin,cursor-22-index*14,note,7.6,muted,max_width=content_w)
    text(margin,28,f"来源：官方月报明细 · {data['role']['nickname']} · UID {data['role']['game_uid']}",7.3,muted)
    c.showPage();c.save()
    return {
        'month':month,'filename':destination.name,'pages':1,
        'daily_missing_dates':[day['date'] for day in daily_missing],
        'weekly_missing_starts':[week['week_start'] for week in weekly_missing],
        'daily_missing_amount':sum(day['missing_amount'] for day in daily_missing),
        'weekly_missing_amount':sum(week['missing_amount'] for week in weekly_missing),
        'calendar_bottom':grid_bottom,'details_title_y':title_y,
        'summary_pending_sync':pending_month,'paper_size':'A3' if dense else 'A4',
    }


def combine(paths,destination):
    document=PdfWriter()
    for path in paths:
        source=PdfReader(path)
        assert len(source.pages)==1
        document.add_page(source.pages[0])
    count=len(document.pages)
    for index,page in enumerate(document.pages):
        buffer=io.BytesIO()
        footer=canvas.Canvas(buffer,pagesize=(float(page.mediabox.width),float(page.mediabox.height)))
        footer.setFont('Helvetica',7);footer.setFillColorRGB(.35,.42,.49)
        footer.drawString(float(page.mediabox.width)-48,28,f'{index+1}/{count}')
        footer.save();buffer.seek(0)
        page.merge_page(PdfReader(buffer).pages[0])
    destination=Path(destination);destination.parent.mkdir(parents=True,exist_ok=True)
    with destination.open('wb') as stream:document.write(stream)
    document.close()
    return count


def build_game(game, base=None, allow_incomplete=False, create_previews=True):
    base=Path(base) if base else ROOT/game
    data=build_game_data(game,base=base,allow_incomplete=allow_incomplete)
    reports=base/'01_日历报告'
    monthly=reports/'按月PDF';monthly.mkdir(parents=True,exist_ok=True)
    previews=reports/'预览图片'
    audit=base/'03_核对记录'
    pdfmetrics.registerFont(TTFont(FONT,str(font_path()),subfontIndex=0))
    generated=[]
    for month in data['months']:
        path=monthly/f"{game}_{month[:4]}年{month[5:]}月_日历及缺领明细.pdf"
        entry=render_month(data,month,path)
        generated.append(entry)
        if create_previews:
            try:
                import pymupdf
            except ImportError:
                pass
            else:
                previews.mkdir(exist_ok=True)
                with pymupdf.open(path) as doc:
                    doc[0].get_pixmap(matrix=pymupdf.Matrix(1.5,1.5)).save(str(previews/path.with_suffix('.png').name))
    first,last=data['months'][0],data['months'][-1]
    combined=reports/f'{game}_{first[:4]}年{first[5:]}-{last[5:]}月_合并日历.pdf'
    data['combined_pages']=combine([monthly/entry['filename'] for entry in generated],combined)
    data['combined_pdf']=str(combined.relative_to(base))
    data['generated']=generated
    (audit/'日常与周常核对.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
    with (audit/'周常核对.csv').open('w',encoding='utf-8-sig',newline='') as stream:
        writer=csv.writer(stream)
        writer.writerow(['周一','周日','状态','识别进度','每周目标','实际到账','额外金额','确认缺少金额','当前未检出分项','统计归属月份'])
        status_names={'complete':'已领满','missing':'记录缺项','pending':'未结束待确认','pending_sync':'汇总同步待核','boundary':'数据边界待核对','future':'未到更新日期'}
        for week in data['weeks']:
            writer.writerow([week['week_start'],week['week_last_day'],status_names[week['status']],week['observed'],week['target'],
                             week['actual_total'],week['extra_amount'],week['missing_amount'] if week['status']=='missing' else 0,
                             missing_description(week['missing_parts']),week['owner_month']])
    return data


def main():
    from .main import configure_console
    configure_console()
    games=[build_game(game) for game in ['崩铁','绝区零']]
    paths=[]
    for month in sorted({month for data in games for month in data['months']}):
        for data in games:
            if month in data['months']:
                entry=next(entry for entry in data['generated'] if entry['month']==month)
                paths.append(ROOT/data['game']/'01_日历报告/按月PDF'/entry['filename'])
    destination=ROOT/'崩铁与绝区零_日常与周常日历.pdf'
    pages=combine(paths,destination)
    print(f'总PDF：{destination}；共{pages}页，按月份排列，同月先崩铁后绝区零。',flush=True)


if __name__=='__main__':main()
