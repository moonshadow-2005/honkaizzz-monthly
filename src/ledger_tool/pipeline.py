"""Role discovery, fresh exports and report generation for the portable tool."""
import csv
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

from .ledger_common import API, api_get, browser_session
from .rewards_calendar import build_game, combine

GAME_BIZ = {'崩铁': 'hkrpg_cn', '绝区零': 'nap_cn'}
EXPORTERS = {'崩铁': 'export_starrail.py', '绝区零': 'export_zzz.py'}


def run_export(script, destination, uid, port, log):
    command = [sys.executable, '-B', '-u', '-m', 'ledger_tool.' + script.stem, '--output', str(destination),
               '--uid', str(uid), '--port', str(port), '--allow-summary-lag']
    env = os.environ.copy(); env['PYTHONUTF8'] = '1'; env['PYTHONIOENCODING'] = 'utf-8'
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, encoding='utf-8', errors='replace', env=env) as process:
        for line in process.stdout:
            log(line.rstrip())
        return process.wait()


def new_run_directory(output_root):
    now = datetime.now(ZoneInfo('Asia/Shanghai'))
    stamp = f'{now.year:04d}年{now.month:02d}月{now.day:02d}日_{now:%H%M%S}'
    directory = Path(output_root) / stamp
    suffix = 2
    while directory.exists():
        directory = Path(output_root) / f'{stamp}_{suffix}'; suffix += 1
    directory.mkdir(parents=True)
    return directory


def run_pipeline(port, output_root, app_root, log=print, session_factory=browser_session,
                 export_runner=run_export, report_builder=build_game):
    directory = new_run_directory(output_root)
    result = {'created_at': datetime.now(ZoneInfo('Asia/Shanghai')).isoformat(timespec='seconds'),
              'games': [], 'warnings': [], 'errors': [], 'combined_pdf': None, 'pages': 0}
    pdfs = []
    session = session_factory(port)
    try:
        for game, biz in GAME_BIZ.items():
            response = api_get(session, API + '/binding/api/getUserGameRolesByCookie', {'game_biz': biz})
            roles = response.get('data', {}).get('list', [])
            if not roles:
                log(f'{game}：未绑定角色，自动跳过。')
                result['games'].append({'game': game, 'status': 'not_bound'})
                continue
            for role in roles:
                uid = str(role['game_uid'])
                destination = directory / game
                if len(roles) > 1:
                    destination /= f'UID_{uid}'
                log(f"正在导出 {game} · {role.get('nickname',uid)}（UID {uid}）……")
                try:
                    code = export_runner(Path(app_root) / EXPORTERS[game], destination, uid, port, log)
                    check_file = destination / '03_核对记录/月报完整性核对.json'
                    if not check_file.is_file():
                        raise RuntimeError('拉取未完成，没有生成完整性核对记录。')
                    check = json.loads(check_file.read_text(encoding='utf-8'))
                    if code != 0 or not check.get('all_pages_fetched', check.get('all_passed', False)):
                        raise RuntimeError('分页未完整拉取；已取得的原始响应仍保留。')
                    if not check['all_passed']:
                        message = f'{game}：汇总与明细尚未同步，生成待核对报告；不把相关未检出奖励直接判为缺领。'
                        log(message); result['warnings'].append(message)
                    report = report_builder(game, base=destination, allow_incomplete=True, create_previews=False)
                    for entry in report['generated']:
                        pdfs.append((entry['month'], game, uid,
                                     destination / '01_日历报告/按月PDF' / entry['filename']))
                    result['games'].append({'game': game, 'uid': uid, 'status': 'complete' if check['all_passed'] else 'pending_sync',
                                            'rows': check['total_rows'], 'pages': report['combined_pages'],
                                            'snapshot': check['completed_at'], 'output': str(destination.relative_to(directory))})
                except (RuntimeError, ValueError, KeyError, OSError) as error:
                    message = f'{game} UID {uid}：{error}'
                    log(message); result['errors'].append(message)
    finally:
        session.cookies.clear(); session.close()
    if pdfs:
        pdfs.sort(key=lambda value: (value[0], 0 if value[1] == '崩铁' else 1, value[2]))
        combined = directory / '日常与周常_合并报告.pdf'
        result['pages'] = combine([entry[3] for entry in pdfs], combined)
        result['combined_pdf'] = combined.name
        log(f"报告已生成：{result['pages']} 页，每个角色每个月一页。")
    else:
        result['errors'].append('本次没有可生成报告的数据，请查看上面的登录或拉取提示。')
    (directory / '本次运行结果.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    notes = ['本次拉取与报告结果', f"生成时间：{result['created_at']}",
             f"合并报告：{result['combined_pdf'] or '未生成'}", f"页数：{result['pages']}", '',
             '报告按北京时间每日04:00、每周一04:00检查。每次启动保存到独立目录，不覆盖历史结果。',
             '绝区零空洞周常为40×4，日常活跃周纪为15×4；单笔160不用于识别空洞周常。',
             '补给/月卡的缺少记录不等于已确认当日有领取资格；同期额外领取也不自动映射到其他周。']
    if result['warnings']:
        notes += ['', '待核对：'] + result['warnings']
    if result['errors']:
        notes += ['', '未完成项目：'] + result['errors']
    (directory / '本次报告说明.txt').write_text('\n'.join(notes), encoding='utf-8-sig')
    hashes = {str(p.relative_to(directory)): hashlib.sha256(p.read_bytes()).hexdigest()
              for p in sorted(directory.rglob('*')) if p.is_file() and p.name != 'SHA256.json'}
    (directory / 'SHA256.json').write_text(json.dumps(hashes, ensure_ascii=False, indent=2), encoding='utf-8')
    return directory, result
