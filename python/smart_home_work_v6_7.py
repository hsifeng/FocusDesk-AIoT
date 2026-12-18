import cv2
import mediapipe as mp
import tkinter as tk
from tkinter import messagebox, ttk
import csv
from PIL import Image, ImageTk
import requests
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
import math
import time
import threading
import queue
import json
import winsound
import os

# Credentials stay in a local, git-ignored config.json.
CHANNEL_ID = None
READ_API_KEY = None
CHANNEL_B = None
READ_API_KEY_B = None
WRITE_API_KEY_B = None

def configure_thingspeak():
    global CHANNEL_ID, READ_API_KEY, CHANNEL_B, READ_API_KEY_B, WRITE_API_KEY_B
    config_path = Path(__file__).with_name('config.json')
    try:
        credentials = json.loads(config_path.read_text(encoding='utf-8'))
        names = ('channel_a_id','channel_a_read_key','channel_b_id','channel_b_read_key','channel_b_write_key')
        values = [str(credentials[k]).strip() for k in names]
        if any(not value or value.lower() in ('none','null') or value.startswith('YOUR_') for value in values):
            raise ValueError('missing configuration')
        if not values[0].isdigit() or not values[2].isdigit() or values[0] == values[2]:
            raise ValueError('invalid channel ID')
        CHANNEL_ID, READ_API_KEY, CHANNEL_B, READ_API_KEY_B, WRITE_API_KEY_B = values
        return True
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return False

LAPTOP_UPLOAD_INTERVAL_SECONDS = 20
LAPTOP_ENVIRONMENT_READ_INTERVAL_SECONDS = 3
ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS = 20
LIGHT_CALIBRATION_PREPARATION_SECONDS = 5
ACTIVITY_CONFIRMATION_SECONDS = 3
ABSENCE_CONFIRMATION_SECONDS = 5
PHONE_SECONDS = 10
RECOVERY_SECONDS = 5
ENVIRONMENT_DATA_STALE_SECONDS = 90
CLOCK_TOLERANCE_SECONDS = 5
HEAD_DOWN_DEGREES = 20
# Arduino V4.2 firmware intervals (descriptive only; not controlled by Python).
ARDUINO_COMMAND_READ_INTERVAL_SECONDS = 15
ARDUINO_LIGHT_CALIBRATION_SAMPLE_SECONDS = 3
HEAD_CALIBRATION_SECONDS = 3
OBJECT_DETECTION_INTERVAL_SECONDS = 1.5
CAMERA_REFRESH_INTERVAL_MS = 30
INTERFACE_REFRESH_INTERVAL_MS = 100

SETTINGS_PATH = Path(__file__).with_name('smart_home_v6_settings.json')
DEFAULTS = dict(on=50, off=70, angle=20, phone=10, recovery=5, revision=0, calibration=0, head=None, phone_notice=False)

def load_settings():
    try:
        d={**DEFAULTS, **json.loads(SETTINGS_PATH.read_text(encoding='utf-8'))}
        for k,lo,hi in [('on',10,95),('off',15,100),('angle',5,45),('phone',1,30),('recovery',1,15),('revision',0,4294967295),('calibration',0,4294967295)]:
            if type(d[k]) is not int or not lo<=d[k]<=hi: raise ValueError(k)
        if d['on']>=d['off'] or d['calibration']>d['revision']: raise ValueError('threshold')
        if d['head'] is not None and (not isinstance(d['head'],list) or len(d['head'])!=2 or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in d['head'])): raise ValueError('head')
        return d
    except (OSError,ValueError,TypeError): return DEFAULTS.copy()

def classify_head_direction(pitch_delta, yaw_delta, threshold):
    """Head direction is a heuristic, not proof of phone use."""
    if not all(math.isfinite(v) for v in (pitch_delta,yaw_delta,threshold)):
        return '畫面無法判斷'
    if abs(pitch_delta)>=threshold or abs(yaw_delta)>=threshold:
        return '可能正在使用手機'
    return '朝向螢幕（可能使用筆電）'


def circular_reference(values):
    # Unwrap around the circular mean before taking a median: 179° and -179°
    # represent nearly the same orientation, not a neutral 0° reference.
    import statistics
    angles=list(values)
    anchor=math.degrees(math.atan2(sum(math.sin(math.radians(x)) for x in angles),
                                   sum(math.cos(math.radians(x)) for x in angles)))
    offsets=[(x-anchor+180)%360-180 for x in angles]
    return (anchor+statistics.median(offsets)+180)%360-180


def write_session_report(folder,start,end,durations,events,feeds,error,feeds_b,error_b,stop_ok):
    """Create a portable HTML report and retain text, CSV and individual chart files."""
    from html import escape
    from base64 import b64encode
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.dates import DateFormatter
    folder=Path(folder); folder.mkdir(parents=True,exist_ok=True)
    def esc(s): return escape(str(s),quote=True)
    def time_text(t): return t.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    def rows_in_session(rows):
        unique={}
        for f in rows or []:
            try:
                stamp=datetime.fromisoformat(f['created_at'].replace('Z','+00:00'))
                if stamp.tzinfo is None or not start<=stamp<=end: continue
                key=f.get('entry_id')
                unique[('entry',str(key)) if key is not None else ('time',stamp)]=(stamp,f)
            except (TypeError,ValueError,KeyError,AttributeError): pass
        return sorted(unique.values(),key=lambda row:row[0])
    a=rows_in_session(feeds); b=rows_in_session(feeds_b)
    active_b=[row for row in b if str(row[1].get('field4'))=='1']
    def points(rows,field,binary=False):
        out=[]
        for t,f in rows:
            try:
                value=float(f[field])
                if math.isfinite(value) and (not binary or value in (0,1)):
                    out.append((t.astimezone(),value))
            except (KeyError,ValueError,TypeError): pass
        return out
    def vals(p): return [v for _,v in p]
    def stat(p):
        v=vals(p)
        return dict(avg=f'{sum(v)/len(v):.2f}',low=f'{min(v):.1f}',high=f'{max(v):.1f}',n=len(v)) if v else dict(avg='無資料',low='—',high='—',n=0)
    wall_seconds=max(0,(end-start).total_seconds())
    states=[(str(k),float(v)) for k,v in durations.items() if isinstance(v,(float,int)) and math.isfinite(v) and v>0]
    states.sort(key=lambda row:-row[1])
    observed_seconds=sum(v for _,v in states)
    phone_state='可能正在使用手機'
    phone_seconds=sum(v for name,v in states if name==phone_state)
    phone_count=sum(event==phone_state for _,event in events)
    phone_pct=phone_seconds/observed_seconds*100 if observed_seconds else 0
    light=points(a,'field1'); air=points(a,'field2'); sound=points(a,'field3',True)
    light_stats=stat(light); air_stats=stat(air)
    sound_count=sum(v==1 for _,v in sound)
    # Compare nominal sample volume, not measured packet delivery rate.
    def expected(interval):
        return wall_seconds/interval
    def coverage(n,interval,err):
        nominal=expected(interval)
        if err or nominal<1: return '無法評估'
        return f'{n/nominal*100:.0f}%'
    def count_transitions(p):
        v=vals(p)
        return sum(x==0 and y==1 for x,y in zip(v,v[1:]))
    transitions=[(name,points(a,field,True)) for name,field in [('光線提醒燈','field4'),('聲音提醒燈','field5'),('蜂鳴器','field6'),('系統','field8')]]
    def draw_plot(filename,series,binary=False):
        if not any(p for _,p,_ in series): return ''
        fig=Figure(figsize=(8.4,2.6),dpi=135,facecolor='white')
        ax=fig.add_subplot(111)
        for label,p,color in series:
            if not p: continue
            x=[t for t,_ in p]; y=vals(p)
            if binary:
                ax.scatter(x,y,s=28,label=label,color=color,zorder=3)
            else:
                ax.plot(x,y,marker='o',markersize=3,color=color,linewidth=1.7)
        if binary:
            ax.set_yticks([0,1]); ax.set_yticklabels(['0','1']); ax.set_ylim(-.2,1.2)
        else:
            ax.set_ylabel('Raw')
        ax.set_xlim(start.astimezone(),end.astimezone()) if end>start else None
        ax.xaxis.set_major_formatter(DateFormatter('%H:%M:%S',tz=start.astimezone().tzinfo))
        ax.grid(axis='y',alpha=.20)
        ax.spines[['top','right']].set_visible(False)
        ax.tick_params(colors='#64748b',labelsize=8)
        fig.autofmt_xdate(rotation=0,ha='center')
        fig.tight_layout(pad=1.5)
        filepath=folder/filename
        FigureCanvasAgg(fig).print_png(str(filepath))
        if not filepath.is_file(): return ''
        return 'data:image/png;base64,'+b64encode(filepath.read_bytes()).decode('ascii')
    # No external services or JavaScript needed to view the report.
    light_img=draw_plot('field1.png',[('Light',light,'#d18a1c')])
    air_img=draw_plot('field2.png',[('MQ135',air,'#0d9488')])
    sound_img=draw_plot('field3.png',[('Sound',sound,'#6366f1')],True)
    for (name,p),field in zip(transitions,('field4','field5','field6','field8')):
        draw_plot(field+'.png',[(name,p,'#2563eb')],True)
    colors={'朝向螢幕（可能使用筆電）':'#0d9488',phone_state:'#d97706','未偵測到使用者':'#64748b','畫面無法判斷':'#8796aa','判斷中':'#93a4bd','校正中':'#818cf8','在鏡頭前（尚未校正）':'#a78bfa','頭部朝向偏離（活動未確認）':'#d0a34c'}
    segments=[]; legend=[]; angle=0
    for name,sec in states:
        pct=sec/observed_seconds*100
        color=colors.get(name,'#94a3b8')
        end_angle=min(100,angle+pct)
        segments.append(f'{color} {angle:.5f}% {end_angle:.5f}%')
        legend.append(f'<tr><td><i style="background:{color}"></i>{esc(name)}</td><td>{sec:.1f} 秒</td><td>{pct:.1f}%</td></tr>')
        angle=end_angle
    gradient='conic-gradient('+','.join(segments)+')' if segments else '#e2e8f0'
    activity_rows=''.join(legend) or '<tr><td colspan="3">尚無活動時間資料</td></tr>'
    def chart(title,caption,uri,summary=''):
        visual=f'<img src="{uri}" alt="{esc(title)} 時間圖">' if uri else '<div class="empty">此時段沒有有效資料</div>'
        return f'<article class="chart"><h3>{esc(title)}</h3><p>{esc(caption)}</p>{summary}{visual}</article>'
    def mini_stat(d):
        return f'<div class="mini"><b>{esc(d["avg"])}</b><span>平均</span><b>{esc(d["low"])}</b><span>最小</span><b>{esc(d["high"])}</b><span>最大</span></div>'
    event_rows=''.join(f'<tr><td>{esc(t)}</td><td>{esc(e)}</td></tr>' for t,e in events) or '<tr><td colspan="2">無記錄</td></tr>'
    transition_rows=''.join(f'<tr><td>{esc(name)}</td><td>{len(p)}</td><td>{count_transitions(p) if p else "無資料"}</td></tr>' for name,p in transitions)
    stop_text='已確認' if stop_ok else '尚未確認'
    warnings=[]
    if error: warnings.append('IOT A 讀取未完成，環境資料可能不完整。')
    if error_b: warnings.append('IOT B 讀取未完成，AI 上傳資料可能不完整。')
    if len(feeds)>=8000 or len(feeds_b)>=8000: warnings.append('回傳筆數達設定上限，資料可能不完整。')
    if not stop_ok: warnings.append('停止狀態尚未取得雲端確認。')
    warning_html=''.join(f'<div class="warning">{esc(w)}</div>' for w in warnings)
    def kpi(label,value,sub):
        return f'<article class="kpi"><span>{esc(label)}</span><strong>{esc(value)}</strong><small>{esc(sub)}</small></article>'
    mins,secs=divmod(int(observed_seconds),60)
    css="""
    *{box-sizing:border-box}body{margin:0;background:#eff3f8;color:#172638;font-family:'Microsoft JhengHei','Noto Sans TC',system-ui,sans-serif;line-height:1.55}
    main{max-width:1120px;margin:auto;padding:28px 24px 48px}header{background:#13263e;color:#fff;padding:28px 32px;border-radius:16px;display:flex;justify-content:space-between;gap:16px;align-items:center}
    header h1{font-size:32px;margin:0 0 8px}header p{color:#c7d6e8;margin:0;font-size:14px}.print{background:#edf5ff;color:#193a60;border:0;border-radius:8px;padding:11px 16px;font-weight:bold;cursor:pointer;white-space:nowrap}
    h2{font-size:21px;margin:26px 0 12px}h3{margin:0 0 4px;font-size:17px}p{margin:4px 0;color:#516176;font-size:14px}
    .grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin-top:14px}.kpi,.panel,.chart{background:white;border:1px solid #dce4ee;border-radius:12px;padding:18px}
    .kpi span,.kpi small{display:block;color:#62748b;font-size:13px}.kpi strong{display:block;color:#162c46;font-size:27px;margin:4px 0;font-variant-numeric:tabular-nums}
    .activity{display:grid;grid-template-columns:190px 1fr;gap:28px;align-items:center}.donut{width:172px;aspect-ratio:1;border-radius:50%;display:grid;place-items:center;margin:auto}.donut div{background:#fff;border-radius:50%;width:70%;height:70%;display:grid;place-content:center;text-align:center}.donut strong{font-size:25px}.donut small{color:#64748b}
    table{width:100%;border-collapse:collapse;font-size:14px;text-align:left}th{background:#f1f5f9;color:#4a6078;font-weight:600}td,th{padding:10px 12px;border-bottom:1px solid #e4eaf1}td i{display:inline-block;width:10px;height:10px;border-radius:3px;margin-right:8px}
    .charts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.chart img{width:100%;height:auto;display:block;margin-top:10px}.mini{display:grid;grid-template-columns:auto 1fr auto 1fr auto 1fr;gap:5px;align-items:baseline;background:#f4f7fb;border-radius:7px;padding:9px;font-size:12px}.mini b{font-size:15px}.mini span{color:#64748b}.empty{color:#64748b;background:#f1f5f9;padding:28px;text-align:center;margin-top:12px}
    .warning{color:#824b0b;background:#fff4df;border:1px solid #f3d6a0;padding:10px 14px;border-radius:8px;margin:8px 0}
    .scroll{max-height:420px;overflow:auto}.footnote{font-size:12px;color:#62748b;margin:14px 0}.footer{margin-top:24px;font-size:12px;color:#68788b}
    @media(max-width:720px){main{padding:16px 12px}.grid{grid-template-columns:repeat(2,1fr)}.charts,.activity{grid-template-columns:1fr}header{padding:20px}header h1{font-size:25px}.mini{grid-template-columns:auto 1fr}}
    @media print{body{background:white}main{max-width:none;padding:0}.print{display:none}.scroll{max-height:none;overflow:visible}.panel,.chart,.kpi{break-inside:avoid}header,.donut,i{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
    """
    # Static HTML uses CSS and embedded PNGs. Print button intentionally uses the browser's built-in print function.
    html_doc=f"""<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>FocusDesk 監控報告</title><style>{css}</style></head><body><main>
    <header><div><h1>FocusDesk 監控報告</h1><p>{esc(time_text(start))} ～ {esc(time_text(end))}</p></div><button class="print" onclick="window.print()">列印 / 儲存 PDF</button></header>
    {warning_html}
    <div class="grid">{kpi('監控時間',f'{mins:02d}:{secs:02d}','本機狀態累計')}{kpi('可能使用手機',f'{phone_count} 次','依持續偏離／物件線索推測')}{kpi('可能使用手機時間',f'{phone_seconds:.1f} 秒',f'占推測活動 {phone_pct:.1f}%')}{kpi('聲音觸發取樣',f'{sound_count} / {len(sound)}' if sound else '無資料','非實際拍手或事件總數')}</div>
    <h2>活動時間分布</h2><section class="panel activity"><div class="donut" style="background:{gradient}" role="img" aria-label="活動時間分布，詳細數值見表格"><div><strong>{observed_seconds:.1f}s</strong><small>本機觀測</small></div></div><table><thead><tr><th>推測狀態</th><th>時間</th><th>占比</th></tr></thead><tbody>{activity_rows}</tbody></table></section><p class="footnote">頭部偏離可能來自閱讀紙本、看別處等，不代表確實使用手機；不判斷專注程度。</p>
    <h2>環境趨勢</h2><section class="charts">{chart('環境光線','感測器原始數值，不是 lux。',light_img,mini_stat(light_stats))}{chart('空氣感測 MQ135','原始類比數值，不是 ppm 或 AQI。',air_img,mini_stat(air_stats))}{chart('聲音取樣時間軸','1 = 取樣回報觸發；0 = 未觸發。點之間不補值。',sound_img)}<article class="chart"><h3>硬體回報</h3><p>僅統計連續有效取樣由 0 轉為 1 的次數。</p><table><thead><tr><th>裝置</th><th>有效筆數</th><th>開啟轉換</th></tr></thead><tbody>{transition_rows}</tbody></table></article></section>
    <h2>雲端同步</h2><section class="panel"><table><thead><tr><th>通道</th><th>區間內筆數</th><th>名目預期</th><th>取樣量比值（估計）</th></tr></thead><tbody><tr><td>IOT A 環境資料</td><td>{len(a)}</td><td>約 {expected(ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS):.1f}</td><td>{coverage(len(a),ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS,error)}</td></tr><tr><td>IOT B AI 狀態（監控中）</td><td>{len(active_b)}</td><td>約 {expected(LAPTOP_UPLOAD_INTERVAL_SECONDS):.1f}</td><td>{coverage(len(active_b),LAPTOP_UPLOAD_INTERVAL_SECONDS,error_b)}</td></tr></tbody></table><p>停止狀態同步：<b>{stop_text}</b>。IOT B 區間內總筆數（含非監控狀態）：{len(b)}。</p><p class="footnote">名目預期 = 監控起訖秒數 ÷ 固定上傳間隔；取樣量比值不是實際成功率，可能超過 100%，且會受到起訖時間、網路及伺服器限制影響。</p></section>
    <h2>活動與事件紀錄</h2><section class="panel scroll"><table><thead><tr><th>時間</th><th>活動 / 事件</th></tr></thead><tbody>{event_rows}</tbody></table></section>
    <div class="footer">資料來源：本機活動時間、ThingSpeak Read API 回傳；雲端取樣可能漏掉短暫事件。報告不包含攝影機影像或 API Key。</div></main></body></html>"""
    (folder/'monitor_report.html').write_text(html_doc,encoding='utf-8')
    lines=[f'開始: {time_text(start)}',f'結束: {time_text(end)}',f'監控秒數: {wall_seconds:.1f}',f'本機活動累計秒數: {observed_seconds:.1f}',f'可能使用手機事件: {phone_count} 次',f'可能使用手機時間: {phone_seconds:.1f} 秒 ({phone_pct:.1f}%)',f'IOT A 區間內筆數: {len(a)}',f'IOT B 區間內筆數: {len(b)}（監控中 {len(active_b)}）',f'停止狀態同步: {stop_text}',f'光線: 平均 {light_stats["avg"]}，最小 {light_stats["low"]}，最大 {light_stats["high"]}',f'MQ135 原始值: 平均 {air_stats["avg"]}，最小 {air_stats["low"]}，最大 {air_stats["high"]}',f'聲音觸發取樣: {sound_count}/{len(sound)}' if sound else '聲音: 無資料']
    lines.extend(warnings)
    lines.append('活動時間（推測，不判斷專注程度）：')
    lines.extend(f'{n}: {v:.1f} 秒' for n,v in states)
    lines.extend(f'{n} 開啟轉換: {count_transitions(p)}' if p else f'{n}: 無資料' for n,p in transitions)
    lines.append('頭部偏離不等同確定使用手機；雲端可能漏記短暫事件。')
    lines.extend(['','活動紀錄：']+[f'{t} {e}' for t,e in events])
    (folder/'monitor_report.txt').write_text('\n'.join(lines),encoding='utf-8')
    with (folder/'activity_timeline.csv').open('w',encoding='utf-8-sig',newline='') as f:
        writer=csv.writer(f); writer.writerow(['時間','活動或事件']); writer.writerows(events)
    for name,rows in [('iot_a_samples.csv',a),('iot_b_samples.csv',b)]:
        columns=['created_at','entry_id']+[f'field{i}' for i in range(1,9)]
        with (folder/name).open('w',encoding='utf-8-sig',newline='') as f:
            writer=csv.DictWriter(f,fieldnames=columns,extrasaction='ignore'); writer.writeheader(); writer.writerows(row for _,row in rows)
    return folder/'monitor_report.html'


class Monitor:
    def __init__(self, root):
        self.root = root
        self.settings = load_settings()
        self.light_ack = None
        self.light_prep_until = None
        self.light_settings_label = None
        self.last_laptop_upload_ok = None
        self.last_confirmed_laptop_entry = None
        self.laptop_upload_status = '等待同步'
        self.env_feed = None
        self.env_error = None
        self.settings_window = None
        self.running = False
        self.cap = None
        self.pose = None
        self.job = None
        self.results = queue.Queue()
        self.cloud_results = queue.Queue()
        self.last_laptop_upload_attempt = -LAPTOP_UPLOAD_INTERVAL_SECONDS
        self.upload_thread = None
        self.closing = False
        self.stopping = False
        self.events = []
        self.model = None
        self.objects = []
        self.detect_queue = queue.Queue()
        self.detect_thread = None
        self.env_queue = queue.Queue()
        self.env_thread = None
        self.session = 0
        root.title('FocusDesk｜AIoT 工作環境監控 V6.7')
        root.geometry(f'{min(1360,root.winfo_screenwidth()-60)}x{min(870,root.winfo_screenheight()-100)}')
        root.minsize(900, 650)
        root.configure(bg='#0B1322')
        self.help_window = None
        self.detail_window = None
        self.detail_text = tk.StringVar(value='尚未取得雲端資料')
        self.report_folder = None
        self.bg, self.panel, self.tile = '#0B1322', '#152234', '#1C2C40'
        self.fg, self.muted, self.accent, self.ok, self.warn = '#EEF4FC', '#A1B3C8', '#76B9FF', '#68DDB2', '#F6C979'
        self.font = 'Microsoft JhengHei'
        menu_bar = tk.Menu(root)
        settings_menu = tk.Menu(menu_bar, tearoff=False)
        settings_menu.add_command(label='光線 / AI 靈敏度設定', command=self.open_settings)
        settings_menu.add_command(label='重新校正亮度', command=self.request_light_calibration)
        menu_bar.add_cascade(label='設定', menu=settings_menu)
        help_menu = tk.Menu(menu_bar, tearoff=False)
        help_menu.add_command(label='系統說明與更新間隔', command=self.open_system_help)
        help_menu.add_command(label='雲端詳細資訊', command=self.open_cloud_details)
        menu_bar.add_cascade(label='說明', menu=help_menu)
        root.config(menu=menu_bar)
        style = ttk.Style(root)
        style.theme_use('clam')
        style.configure('Treeview', background=self.panel, fieldbackground=self.panel, foreground=self.fg, rowheight=30, borderwidth=0, font=(self.font,10))
        style.configure('Treeview.Heading', background=self.tile, foreground=self.muted, font=(self.font,10,'bold'), relief='flat')
        style.map('Treeview', background=[('selected','#314B67')], foreground=[('selected',self.fg)])
        style.configure('Focus.Horizontal.TProgressbar', troughcolor='#26384D', background=self.accent, borderwidth=0, lightcolor=self.accent, darkcolor=self.accent)
        # Persistent top bar: one main action, timer and settings.
        header=tk.Frame(root,bg=self.bg); header.pack(fill='x',padx=20,pady=(14,12))
        identity=tk.Frame(header,bg=self.bg); identity.pack(side='left')
        self.ui_label(identity,'FocusDesk',22,True,bg=self.bg).pack(anchor='w')
        self.ui_label(identity,'AIoT 工作環境監控',10,color=self.muted,bg=self.bg).pack(anchor='w')
        header_actions=tk.Frame(header,bg=self.bg); header_actions.pack(side='right')
        self.session_badge=self.ui_label(header_actions,'尚未開始',10,True,bg=self.tile,color=self.muted)
        self.session_badge.pack(side='left',padx=(0,12),ipadx=8,ipady=6)
        self.clock=self.ui_label(header_actions,'00:00:00',18,True,bg=self.bg); self.clock.pack(side='left',padx=(0,14))
        self.button=self.ui_button(header_actions,'開始監控',self.toggle,primary=True,width=12); self.button.pack(side='left',padx=(0,8))
        self.ui_button(header_actions,'設定',self.open_settings,width=6).pack(side='left',padx=(0,8))
        self.ui_button(header_actions,'說明',self.open_system_help,width=6).pack(side='left')
        body=tk.Frame(root,bg=self.bg); body.pack(fill='both',expand=True,padx=20,pady=(0,14))
        body.grid_columnconfigure(0,weight=6,minsize=435)
        body.grid_columnconfigure(1,weight=5,minsize=405)
        body.grid_rowconfigure(0,weight=1)
        left=tk.Frame(body,bg=self.bg); left.grid(row=0,column=0,sticky='nsew',padx=(0,12))
        left.grid_rowconfigure(0,weight=3,minsize=300,uniform='left_panels')
        left.grid_rowconfigure(1,weight=2,minsize=150,uniform='left_panels')
        left.grid_columnconfigure(0,weight=1)
        camera_card=tk.Frame(left,bg=self.panel,highlightbackground='#25374A',highlightthickness=1)
        camera_card.grid(row=0,column=0,sticky='nsew',pady=(0,12))
        camera_card.grid_propagate(False)
        camera_card.grid_columnconfigure(0,weight=1); camera_card.grid_rowconfigure(1,weight=1)
        camera_top=tk.Frame(camera_card,bg=self.panel); camera_top.grid(row=0,column=0,sticky='ew',padx=14,pady=(10,8))
        self.ui_label(camera_top,'即時攝影機',13,True).pack(side='left')
        self.camera_state=self.ui_label(camera_top,'未啟動',10,color=self.muted); self.camera_state.pack(side='right')
        preview=tk.Frame(camera_card,bg='#070C15',height=220)
        preview.grid(row=1,column=0,sticky='nsew',padx=12); preview.pack_propagate(False)
        self.camera=tk.Label(preview,text='攝影機未開啟\n按「開始監控」即可啟動',bg='#070C15',fg=self.muted,font=(self.font,13),justify='center')
        self.camera.pack(fill='both',expand=True)
        activity_card=tk.Frame(camera_card,bg=self.panel); activity_card.grid(row=2,column=0,sticky='ew',padx=14,pady=(8,12))
        self.activity=self.ui_label(activity_card,'等待開始監控',15,True,color=self.ok,wrap=400)
        self.activity.config(height=1)
        self.activity.pack(fill='x')
        # Fixed-height slots: changing activity, countdown, or angle text never changes the card geometry.
        self.pending_activity=self.ui_label(activity_card,'',10,color=self.accent,wrap=400)
        self.pending_activity.config(height=1)
        self.pending_activity.pack(fill='x')
        self.status=self.ui_label(activity_card,'先自然看向螢幕，再校正頭部方向。',10,color=self.muted,wrap=400)
        self.status.config(height=1)
        self.status.pack(fill='x',pady=(0,5))
        self.head_button=self.ui_button(activity_card,'校正頭部方向',self.calibrate,width=16); self.head_button.pack(anchor='w')
        self.head_button.config(state='disabled')
        activity_card.bind('<Configure>',lambda e:[w.config(wraplength=max(220,e.width-8)) for w in (self.activity,self.pending_activity,self.status)])
        timeline_card=tk.Frame(left,bg=self.panel,highlightbackground='#25374A',highlightthickness=1)
        timeline_card.grid(row=1,column=0,sticky='nsew')
        timeline_card.pack_propagate(False)
        time_top=tk.Frame(timeline_card,bg=self.panel); time_top.pack(fill='x',padx=14,pady=(10,8))
        self.ui_label(time_top,'活動時間軸',14,True).pack(side='left')
        self.event_badge=self.ui_label(time_top,'0 筆事件',10,color=self.muted); self.event_badge.pack(side='right')
        self.ui_button(time_top,'回到最新',self.scroll_to_latest,width=8).pack(side='right',padx=(0,8))
        report_bar=tk.Frame(timeline_card,bg=self.panel); report_bar.pack(side='bottom',fill='x',padx=12,pady=(0,10))
        self.report_path=self.ui_label(report_bar,'結束監控後自動產生報告',10,color=self.muted,wrap=270)
        self.report_path.pack(side='left',fill='x',expand=True)
        self.report_button=self.ui_button(report_bar,'開啟報告',self.open_report,width=9); self.report_button.pack(side='right')
        self.report_button.config(state='disabled')
        table=tk.Frame(timeline_card,bg=self.panel); table.pack(fill='both',expand=True,padx=12,pady=(0,8))
        self.timeline=ttk.Treeview(table,columns=('time','event'),show='headings',selectmode='browse',height=4)
        self.timeline.heading('time',text='時間'); self.timeline.heading('event',text='活動 / 事件')
        self.timeline.column('time',width=88,minwidth=74,stretch=False,anchor='center')
        self.timeline.column('event',width=310,minwidth=180,stretch=True)
        scroll=ttk.Scrollbar(table,orient='vertical',command=self.timeline.yview); self.timeline.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right',fill='y'); self.timeline.pack(fill='both',expand=True)
        for tag,color in [('activity',self.ok),('warning',self.warn),('system',self.accent)]: self.timeline.tag_configure(tag,foreground=color)
        self.timeline.bind('<Double-1>',self.show_event_detail)
        # Right-hand scrollable dashboard, independent from webcam/timeline.
        right=tk.Frame(body,bg=self.bg); right.grid(row=0,column=1,sticky='nsew')
        canvas=tk.Canvas(right,bg=self.bg,highlightthickness=0,borderwidth=0)
        dash_scroll=ttk.Scrollbar(right,orient='vertical',command=canvas.yview)
        dash_scroll.pack(side='right',fill='y'); canvas.pack(side='left',fill='both',expand=True)
        canvas.configure(yscrollcommand=dash_scroll.set)
        dash=tk.Frame(canvas,bg=self.bg)
        window=canvas.create_window(0,0,anchor='nw',window=dash)
        dash.bind('<Configure>',lambda e:canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>',lambda e:canvas.itemconfigure(window,width=e.width))
        def dashboard_wheel(e):
            if e.num==4: units=-1
            elif e.num==5: units=1
            else: units=-int(e.delta/120) if e.delta else 0
            canvas.yview_scroll(units,'units')
            return 'break'
        self.dash_canvas=canvas
        # Bind wheel to dashboard subtree only (do not steal events from other widgets).
        def bind_wheel(widget):
            widget.bind('<MouseWheel>',dashboard_wheel,add='+')
            widget.bind('<Button-4>',dashboard_wheel,add='+')
            widget.bind('<Button-5>',dashboard_wheel,add='+')
            for child in widget.winfo_children(): bind_wheel(child)
        env_card=self.ui_card(dash,'環境監測','IOT A · D1 mini')
        env_status_row=tk.Frame(env_card,bg=self.panel)
        self.env=self.ui_label(env_status_row,'等待開始',11,True,color=self.muted)
        env_status_row.pack(fill='x',pady=(0,6))
        self.env.pack(side='left')
        self.light_button=self.ui_button(env_status_row,'校正亮度',self.request_light_calibration,width=10)
        self.light_button.pack(side='right')
        self.light_button.config(state='disabled')
        metrics=tk.Frame(env_card,bg=self.panel); metrics.pack(fill='x')
        metrics.grid_columnconfigure(0,weight=1,uniform='metrics'); metrics.grid_columnconfigure(1,weight=1,uniform='metrics')
        self.light_value,self.light_sub=self.metric_tile(metrics,0,'環境亮度','—','等待資料')
        self.air_value,self.air_sub=self.metric_tile(metrics,1,'空氣感測','—','MQ135 原始值')
        self.light_progress=ttk.Progressbar(env_card,style='Focus.Horizontal.TProgressbar',maximum=100,mode='determinate')
        self.light_progress.pack(fill='x',pady=(10,4))
        self.light_threshold=self.ui_label(env_card,'相對亮度需先校正',10,color=self.muted,wrap=340); self.light_threshold.pack(fill='x')
        self.light_countdown=self.ui_label(env_card,'等待校正',10,True,color=self.accent,wrap=345)
        self.light_countdown.pack(fill='x',pady=(5,0))
        self.light_info=self.ui_label(env_card,'等待 Arduino 回報',9,color=self.muted,wrap=345)
        self.light_info.pack(fill='x',pady=(2,0))
        states=tk.Frame(env_card,bg=self.panel); states.pack(fill='x',pady=(6,0))
        self.sound_state=self.state_row(states,'聲音偵測')
        self.light_led_state=self.state_row(states,'光線提醒燈')
        self.sound_led_state=self.state_row(states,'聲音提醒燈')
        self.buzzer_state=self.state_row(states,'蜂鳴器')
        self.sample_note=self.ui_label(env_card,'硬體狀態為最近一次雲端取樣',9,color=self.muted,wrap=345)
        self.sample_note.pack(fill='x',pady=(5,0))
        sync_card=self.ui_card(dash,'雲端同步','ThingSpeak')
        self.read_timer=self.sync_row(sync_card,'電腦讀取環境資料','—',LAPTOP_ENVIRONMENT_READ_INTERVAL_SECONDS)
        self.arduino_timer=self.sync_row(sync_card,'感測器上傳環境資料（預估）','—',ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS)
        self.upload_timer=self.sync_row(sync_card,'電腦上傳 AI 狀態','—',LAPTOP_UPLOAD_INTERVAL_SECONDS)
        self.cloud=self.ui_label(sync_card,'AI 狀態：等待開始',10,color=self.muted,wrap=340); self.cloud.pack(fill='x',pady=(5,3))
        self.last_update=self.ui_label(sync_card,'最近環境資料：—',10,color=self.muted,wrap=340); self.last_update.pack(fill='x')
        self.ui_button(sync_card,'雲端詳細資訊',self.open_cloud_details,width=15).pack(anchor='w',pady=(8,0))
        bind_wheel(canvas)
        root.protocol('WM_DELETE_WINDOW', self.close)
        root.after(INTERFACE_REFRESH_INTERVAL_MS,self.poll)

    def ui_label(self,parent,text,size=11,bold=False,color=None,bg=None,wrap=0):
        return tk.Label(parent,text=text,font=(self.font,size,'bold' if bold else 'normal'),fg=color or self.fg,
                        bg=bg or self.panel,anchor='w',justify='left',wraplength=wrap)

    def ui_button(self,parent,text,command,primary=False,width=12):
        return tk.Button(parent,text=text,command=command,width=width,relief='flat',bd=0,
                         bg='#2367CB' if primary else self.tile,fg=self.fg,
                         activebackground='#397ED9' if primary else '#314B67',activeforeground=self.fg,
                         disabledforeground='#8494A7',font=(self.font,10,'bold'),cursor='hand2',pady=7)

    def ui_card(self,parent,title,subtitle):
        outer=tk.Frame(parent,bg=self.panel,highlightbackground='#25374A',highlightthickness=1)
        outer.pack(fill='x',pady=(0,9))
        inner=tk.Frame(outer,bg=self.panel); inner.pack(fill='x',padx=14,pady=9)
        head=tk.Frame(inner,bg=self.panel); head.pack(fill='x',pady=(0,8))
        self.ui_label(head,title,15,True).pack(side='left')
        if subtitle: self.ui_label(head,subtitle,9,color=self.muted).pack(side='right')
        return inner

    def metric_tile(self,parent,column,title,value,subtitle):
        tile=tk.Frame(parent,bg=self.tile)
        tile.grid(row=0,column=column,sticky='nsew',padx=(0,5) if column==0 else (5,0))
        self.ui_label(tile,title,10,color=self.muted,bg=self.tile).pack(fill='x',padx=12,pady=(9,0))
        val=self.ui_label(tile,value,26,True,bg=self.tile); val.pack(fill='x',padx=12)
        sub=self.ui_label(tile,subtitle,10,color=self.muted,bg=self.tile,wrap=145); sub.pack(fill='x',padx=12,pady=(0,10))
        return val,sub

    def state_row(self,parent,title):
        row=tk.Frame(parent,bg=self.tile); row.pack(fill='x',pady=1)
        self.ui_label(row,title,10,bg=self.tile).pack(side='left',padx=10,pady=3)
        badge=self.ui_label(row,'未取得資料',10,True,color=self.muted,bg=self.tile)
        badge.pack(side='right',padx=10,pady=3)
        return badge

    def sync_row(self,parent,title,initial,total):
        row=tk.Frame(parent,bg=self.panel); row.pack(fill='x',pady=(2,3))
        self.ui_label(row,title,10,color=self.muted).pack(side='left')
        label=self.ui_label(row,initial,11,True,color=self.accent); label.pack(side='right')
        bar=ttk.Progressbar(parent,style='Focus.Horizontal.TProgressbar',maximum=total,mode='determinate')
        bar.pack(fill='x',pady=(0,4))
        return label,bar,total

    def set_timer(self,timer,text,remaining=None):
        label,bar,total=timer
        label.config(text=text)
        bar['value']=0 if remaining is None else max(0,min(total,total-remaining))

    def request_light_calibration(self):
        if not self.running:
            messagebox.showinfo('亮度校正','請先開始監控，再校正亮度。',parent=self.root)
            return
        if self.light_prep_until is not None:
            return
        self.light_prep_until=time.monotonic()+LIGHT_CALIBRATION_PREPARATION_SECONDS
        self.log('開始亮度校正準備')
        self.render_countdowns()

    def open_cloud_details(self):
        if self.detail_window is not None and self.detail_window.winfo_exists():
            self.detail_window.lift(); return
        win=tk.Toplevel(self.root); self.detail_window=win
        win.title('雲端詳細資訊'); win.geometry('580x330'); win.configure(bg=self.panel)
        self.ui_label(win,'ThingSpeak 連線詳細資訊',16,True).pack(anchor='w',padx=18,pady=(16,10))
        tk.Label(win,textvariable=self.detail_text,font=(self.font,11),bg=self.panel,fg=self.fg,anchor='w',justify='left',wraplength=530).pack(fill='both',expand=True,padx=18,pady=8)
        self.ui_button(win,'關閉',win.destroy,width=9).pack(pady=12)

    def show_event_detail(self,event=None):
        selection=self.timeline.selection()
        if selection:
            stamp,description=self.timeline.item(selection[0],'values')
            messagebox.showinfo('活動紀錄',f'{stamp}\n\n{description}',parent=self.root)

    def open_report(self):
        if self.report_folder and self.report_folder.is_dir():
            try: os.startfile(str(self.report_folder/'monitor_report.html' if (self.report_folder/'monitor_report.html').is_file() else self.report_folder))
            except OSError: messagebox.showinfo('報告位置',str(self.report_folder),parent=self.root)

    def toggle(self):
        if self.running:
            self.stop()
            return
        if self.stopping:
            return
        self.cap = cv2.VideoCapture(0)
        if not self.cap.isOpened():
            self.cap.release()
            messagebox.showerror('錯誤', '無法開啟 Webcam')
            return
        self.pose = mp.solutions.pose.Pose(min_detection_confidence=0.5, min_tracking_confidence=0.5)
        self.start = datetime.now(timezone.utc)
        self.phone_since = None
        self.count = 0
        self.alert = False
        self.running = True
        self.laptop_upload_status = '等待同步'
        self.snapshot = (2, None, 0, 1)
        self.session += 1
        self.events.clear()
        self.timeline.delete(*self.timeline.get_children())
        self.objects = []
        self.object_time = 0
        self.last_detect = self.last_environment_read_attempt = -100
        self.last_entry = None
        self.env_feed = None
        self.light_ack = None
        self.env_error = None
        self.env_read_at = None
        self.env_timing = None
        self.head_reference = self.settings["head"]
        self.head_samples = []
        self.head_sample = None
        self.yaw_sample = None
        self.calibration_until = 0
        self.was_dark = False
        self.last_model_error = None
        self.candidate = self.current_activity = None
        self.candidate_since = time.monotonic()
        self.last_status = None
        self.durations = {}
        self.duration_tick = time.monotonic()
        self.current_activity = "判斷中"
        self.object_time = 0
        self.log('開始筆電工作監控')
        self.activity.config(text='正在判斷活動',fg=self.accent)
        self.pending_activity.config(text='')
        self.button.config(text='結束監控',bg='#B77A37')
        self.head_button.config(state='normal')
        self.light_button.config(state='normal')
        self.camera_state.config(text='監控中',fg=self.ok)
        self.session_badge.config(text='監控中',fg=self.ok)
        self.render_env()
        self.frame()

    def frame(self):
        if not self.running:
            return
        ok, frame = self.cap.read()
        now = time.monotonic()
        self.head_sample = None
        self.yaw_sample = None
        activity = '畫面無法判斷'
        if ok:
            if now-self.last_detect >= OBJECT_DETECTION_INTERVAL_SECONDS and (self.detect_thread is None or not self.detect_thread.is_alive()):
                self.last_detect = now
                self.detect_thread = threading.Thread(target=self.detect, args=(frame.copy(),self.session),daemon=True)
                self.detect_thread.start()
            result = self.pose.process(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
            if result.pose_landmarks:
                p = result.pose_landmarks.landmark
                h,w = frame.shape[:2]
                activity = self.classify(p,w,h)
                mp.solutions.drawing_utils.draw_landmarks(frame,result.pose_landmarks,mp.solutions.pose.POSE_CONNECTIONS)
            else:
                activity = '未偵測到使用者'
            h,w = frame.shape[:2]
            available_w = max(1, self.camera.winfo_width()-4)
            available_h = max(1, self.camera.winfo_height()-4)
            scale = min(available_w/w if w else 1, available_h/h if h else 1, 1.0)
            frame = cv2.resize(frame,(max(1,int(w*scale)),max(1,int(h*scale))))
            photo = ImageTk.PhotoImage(Image.fromarray(cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)))
            self.camera.config(image=photo,text='',width=1,height=1)
            self.camera.image = photo
        if self.calibration_until and now>self.calibration_until+2:
            self.calibration_until=0
            self.log('校正失敗：臉部關鍵點不足','warning')
        self.accumulate(now)
        if activity != self.candidate:
            self.candidate, self.candidate_since = activity, now
        delay = (ABSENCE_CONFIRMATION_SECONDS if activity == '未偵測到使用者' else self.settings["phone"] if activity == '可能正在使用手機' else self.settings["recovery"] if activity == '朝向螢幕（可能使用筆電）' else ACTIVITY_CONFIRMATION_SECONDS)
        if activity != self.current_activity and now-self.candidate_since >= delay:
            self.current_activity = activity
            if activity == '可能正在使用手機': self.count += 1
            self.log(activity,'activity')
            if activity == '可能正在使用手機' and self.settings['phone_notice']:
                try: winsound.PlaySound('SystemAsterisk', winsound.SND_ALIAS | winsound.SND_ASYNC)
                except RuntimeError: pass
        pending = max(0, now-self.candidate_since)
        self.activity.config(fg=self.warn if self.current_activity=='可能正在使用手機' else self.ok if self.current_activity=='朝向螢幕（可能使用筆電）' else self.accent,text=self.current_activity)
        short_activity={
            '朝向螢幕（可能使用筆電）':'朝向螢幕',
            '頭部朝向偏離（活動未確認）':'頭部偏離',
            '可能正在使用手機':'可能使用手機',
            '在鏡頭前（尚未校正）':'尚未校正',
        }.get(activity,activity)
        self.pending_activity.config(text=f'判定中：{short_activity}　{min(pending,delay):.1f}/{delay} 秒' if activity != self.current_activity else '')
        if self.calibration_until:
            status_text=f'校正中：自然看螢幕（{max(0,math.ceil(self.calibration_until-now))} 秒）'
        elif self.head_reference and self.head_sample is not None and self.yaw_sample is not None:
            status_text=f'頭部方向已校正｜上下 {self.head_sample:+.1f}°　左右 {self.yaw_sample:+.1f}°'
        elif self.head_reference:
            status_text='頭部方向已校正｜等待有效角度'
        else:
            status_text='請先校正頭部朝向'
        self.status.config(text=status_text)
        # Field1: 1 = possible phone activity, 2 = no phone reminder.
        self.snapshot = (1 if self.current_activity == '可能正在使用手機' and activity == self.current_activity else 2,None,self.count,1)
        self.maybe_upload(self.snapshot)
        elapsed = int((datetime.now(timezone.utc)-self.start).total_seconds())
        self.clock.config(text=f'{elapsed//3600:02}:{elapsed//60%60:02}:{elapsed%60:02}')
        if now-self.last_environment_read_attempt >= LAPTOP_ENVIRONMENT_READ_INTERVAL_SECONDS and (self.env_thread is None or not self.env_thread.is_alive()):
            self.last_environment_read_attempt = now
            self.env_thread = threading.Thread(target=self.read_env,args=(self.session,),daemon=True)
            self.env_thread.start()
        self.job = self.root.after(CAMERA_REFRESH_INTERVAL_MS,self.frame)

    def accumulate(self, now):
        state = self.current_activity or '判斷中'
        self.durations[state] = self.durations.get(state,0) + max(0,now-self.duration_tick)
        self.duration_tick = now

    def log(self, event, tag='system'):
        stamp = datetime.now().astimezone().isoformat(timespec='seconds')
        self.events.append((stamp,event))
        self.event_badge.config(text=f'{len(self.events)} 筆事件')
        # Follow new events only when the reader is already at the bottom.
        follow_latest=not self.timeline.get_children() or self.timeline.yview()[1]>=0.995
        item = self.timeline.insert('', 'end', values=(stamp[11:19],event),tags=(tag,))
        if follow_latest:
            self.timeline.see(item)

    def scroll_to_latest(self):
        self.timeline.yview_moveto(1.0)

    def detect(self, frame, session):
        try:
            if self.model is None:
                from ultralytics import YOLO
                self.model = YOLO('yolo11n.pt')
            result = self.model.predict(frame,imgsz=640,conf=.25,verbose=False,classes=[67])[0]
            objects = [(result.names[int(b.cls.item())],b.xyxy[0].tolist()) for b in result.boxes]
            self.detect_queue.put((session,objects,None))
        except Exception as e:
            self.detect_queue.put((session,[],type(e).__name__))

    def classify(self,p,w,h):
        visible = lambda i: p[i].visibility >= .6 and 0 <= p[i].x <= 1 and 0 <= p[i].y <= 1
        if not visible(0):
            return '畫面無法判斷'
        if not self.calibration_until and time.monotonic()-self.object_time < 5:
            for name,(x1,y1,x2,y2) in self.objects:
                if name != 'cell phone':
                    continue
                for i in (15,16):
                    if visible(i):
                        x,y=p[i].x*w,p[i].y*h
                        margin=.08*min(w,h)
                        if x1-margin<=x<=x2+margin and y1-margin<=y<=y2+margin:
                            return '可能正在使用手機'
        if not all(visible(i) for i in (0,2,5,7,8)):
            return '畫面無法判斷'
        # Estimate head orientation with a generic 3D face model and solvePnP.
        # This is an approximate angle, not a measurement of gaze or phone use.
        import numpy as np
        model = np.array([(0,0,0),(-32,-30,-30),(32,-30,-30),(-75,0,-65),(75,0,-65),(-25,28,-25),(25,28,-25)],dtype=np.float64)
        ids = (0,2,5,7,8,9,10)
        if not all(visible(i) for i in ids):
            return '畫面無法判斷'
        points = np.array([(p[i].x*w,p[i].y*h) for i in ids],dtype=np.float64)
        camera = np.array([[w,0,w/2],[0,w,h/2],[0,0,1]],dtype=np.float64)
        try:
            ok, rotation, _ = cv2.solvePnP(model,points,camera,np.zeros((4,1)),flags=cv2.SOLVEPNP_ITERATIVE)
            if not ok: return '畫面無法判斷'
            matrix,_ = cv2.Rodrigues(rotation)
            pitch,yaw,_ = cv2.RQDecomp3x3(matrix)[0]
            sample=(float(pitch),float(yaw))
            if not all(math.isfinite(v) for v in sample): return '畫面無法判斷'
        except cv2.error:
            return '畫面無法判斷'
        now=time.monotonic()
        if self.calibration_until:
            self.head_samples.append(sample)
            if now>=self.calibration_until:
                if len(self.head_samples)>=5:
                    self.head_reference=tuple(circular_reference(v) for v in zip(*self.head_samples))
                    self.settings['head']=list(self.head_reference)
                    self.save_settings()
                    self.log('頭部方向校正完成')
                else: self.log('校正資料不足','warning')
                self.calibration_until=0
            return '校正中'
        if self.head_reference:
            pitch_delta=(sample[0]-self.head_reference[0]+180)%360-180
            yaw_delta=(sample[1]-self.head_reference[1]+180)%360-180
            self.head_sample=pitch_delta
            self.yaw_sample=yaw_delta
            return classify_head_direction(pitch_delta,yaw_delta,self.settings["angle"])
        return '在鏡頭前（尚未校正）'

    def calibrate(self):
        if not self.running: return
        self.head_samples=[]
        self.head_reference=None
        self.head_sample=None
        self.yaw_sample=None
        self.candidate=None
        self.calibration_until=time.monotonic()+HEAD_CALIBRATION_SECONDS
        self.log('開始頭部方向校正')

    def save_settings(self):
        try:
            tmp=SETTINGS_PATH.with_suffix('.tmp')
            tmp.write_text(json.dumps(self.settings,ensure_ascii=False,indent=2),encoding='utf-8'); tmp.replace(SETTINGS_PATH)
        except OSError as e: messagebox.showwarning('設定儲存失敗',str(e))

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.lift(); return
        win=tk.Toplevel(self.root); self.settings_window=win; win.title('FocusDesk｜靈敏度設定')
        win.configure(bg=self.panel)
        win.geometry('530x640'); win.minsize(480,600)
        panel=tk.Frame(win,bg=self.panel); panel.pack(fill='both',expand=True,padx=18,pady=14)
        self.ui_label(panel,'靈敏度設定',17,True).pack(fill='x')
        self.ui_label(panel,'調整門檻後請按套用，設定會保存到下次使用。',10,color=self.muted,wrap=470).pack(fill='x',pady=(3,9))
        variables={}
        specs=[('on','相對亮度低於此值時開燈 (%)',10,95),('off','相對亮度高於此值時關燈 (%)',15,100),
               ('angle','上下／左右偏離門檻 (度)',5,45),('phone','可能使用手機：持續時間 (秒)',1,30),('recovery','恢復朝向螢幕：持續時間 (秒)',1,15)]
        for k,label,lo,hi in specs:
            v=tk.IntVar(value=self.settings[k]); variables[k]=v
            tk.Scale(panel,label=label,from_=lo,to=hi,orient='horizontal',variable=v,length=320,
                     bg=self.panel,fg=self.fg,troughcolor=self.tile,activebackground=self.accent,
                     highlightthickness=0,bd=0,font=(self.font,10)).pack(fill='x',pady=1)
        notice=tk.BooleanVar(value=self.settings['phone_notice'])
        tk.Checkbutton(panel,text='可能使用手機時播放電腦提示音',variable=notice,bg=self.panel,fg=self.fg,
                       selectcolor=self.tile,activebackground=self.panel,activeforeground=self.fg,font=(self.font,10)).pack(anchor='w',pady=5)
        feedback=self.ui_label(panel,'',10,color=self.ok,wrap=470)
        def reset_defaults():
            for k,v in variables.items(): v.set(DEFAULTS[k])
            notice.set(DEFAULTS['phone_notice'])
            feedback.config(text='已載入預設值，請按套用後才會生效。')
        def apply(cal=False):
            if cal and not self.running:
                messagebox.showinfo('亮度校正','請先開始監控，再校正亮度。',parent=win); return
            d={k:v.get() for k,v in variables.items()}
            if d['on']>=d['off']: messagebox.showwarning('門檻錯誤','開燈門檻必須低於關燈門檻',parent=win); return
            changed=any(d[k]!=self.settings[k] for k in ('on','off'))
            self.settings.update(d)
            self.settings['phone_notice']=notice.get()
            if changed or cal:
                rev=max(int(time.time()),self.settings['revision']+1,(self.light_ack[0]+1 if self.light_ack else 1))
                self.settings['revision']=rev
                if cal: self.light_prep_until=time.monotonic()+LIGHT_CALIBRATION_PREPARATION_SECONDS
                self.light_info.config(text='光線設定等待雲端傳送與 Arduino 確認')
            if self.running:
                self.candidate=None; self.candidate_since=time.monotonic()
                self.log('已更新靈敏度設定'+('，開始亮度校正準備' if cal else ''))
            self.save_settings()
            feedback.config(text='設定已套用；光線門檻將等待雲端同步。')
        actions=tk.Frame(panel,bg=self.panel); actions.pack(fill='x',pady=(5,2))
        self.ui_button(actions,'套用並儲存',apply,primary=True,width=12).pack(side='left',padx=(0,8))
        self.ui_button(actions,'恢復預設',reset_defaults,width=10).pack(side='left')
        self.ui_button(actions,'關閉',win.destroy,width=7).pack(side='right')
        feedback.pack(fill='x',pady=(4,0))
        self.light_settings_label=self.ui_label(panel,'亮度校正：待命',10,color=self.accent,wrap=450)
        self.light_settings_label.pack(fill='x',pady=(5,3))
        self.ui_button(panel,'套用並校正亮度',lambda:apply(True),width=16).pack(anchor='w')

    def open_system_help(self):
        if self.help_window is not None and self.help_window.winfo_exists():
            self.help_window.destroy()
        win = tk.Toplevel(self.root)
        self.help_window = win
        win.title('系統說明與更新間隔')
        win.geometry('840x610')
        win.minsize(620, 420)
        ttk.Label(win, text='系統說明', font=('Microsoft JhengHei', 17, 'bold')).pack(anchor='w', padx=16, pady=(14, 5))
        ttk.Label(win, text='電腦與 D1 mini 不直接通訊，所有資料透過 ThingSpeak 傳遞。', wraplength=580).pack(anchor='w', padx=16, pady=(0, 12))
        book = ttk.Notebook(win)
        book.pack(fill='both', expand=True, padx=16, pady=(0, 8))
        rows = [
            ('電腦讀取環境資料（IOT A）', f'{LAPTOP_ENVIRONMENT_READ_INTERVAL_SECONDS} 秒', '讀取光線、空氣、聲音及硬體狀態'),
            ('D1 mini 上傳環境資料（IOT A）', f'{ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS} 秒', 'V4.2 韌體設定；預估上傳時間'),
            ('電腦上傳 AI 狀態（IOT B）', f'{LAPTOP_UPLOAD_INTERVAL_SECONDS} 秒', '同步活動、監控狀態及校正設定'),
            ('D1 mini 讀取 AI 狀態（IOT B）', f'{ARDUINO_COMMAND_READ_INTERVAL_SECONDS} 秒', 'V4.2 韌體設定；讀取提醒和校正指令'),
            ('環境資料過期判定', f'{ENVIRONMENT_DATA_STALE_SECONDS} 秒', '超過此時間顯示資料過期'),
            ('一般活動確認', f'{ACTIVITY_CONFIRMATION_SECONDS} 秒', '狀態持續穩定後記錄'),
            ('離開鏡頭確認', f'{ABSENCE_CONFIRMATION_SECONDS} 秒', '未偵測到使用者持續時間'),
            ('可能使用手機判定', f"{self.settings['phone']} 秒", '頭部上下／左右偏離或手機物件線索的持續時間，可在設定調整'),
            ('恢復朝向螢幕確認', f"{self.settings['recovery']} 秒", '可在靈敏度設定調整'),
            ('頭部方向校正', f'{HEAD_CALIBRATION_SECONDS} 秒', '記錄自然朝向螢幕的基準'),
            ('亮度校正準備', f'{LIGHT_CALIBRATION_PREPARATION_SECONDS} 秒', '倒數結束後排入雲端傳送'),
            ('D1 mini 亮度取樣', f'約 {ARDUINO_LIGHT_CALIBRATION_SAMPLE_SECONDS} 秒', '收到指令後取樣，仍需等雲端回報'),
            ('物件辨識間隔', f'{OBJECT_DETECTION_INTERVAL_SECONDS} 秒', '辨識工作完成且間隔達標才再執行'),
            ('攝影機畫面排程', f'{CAMERA_REFRESH_INTERVAL_MS} 毫秒', '實際速度受影像處理時間影響'),
            ('介面倒數刷新', f'{INTERFACE_REFRESH_INTERVAL_MS} 毫秒', '更新顯示，不代表每次都存取雲端')
        ]
        timing_page = ttk.Frame(book)
        book.add(timing_page, text='更新間隔')
        tree = ttk.Treeview(timing_page, columns=('task','interval','meaning'), show='headings', height=12)
        for col, title, width in [('task','功能',255),('interval','時間',100),('meaning','說明',390)]:
            tree.heading(col, text=title)
            tree.column(col, width=width, minwidth=80, anchor='w')
        scroll = ttk.Scrollbar(timing_page, orient='vertical', command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        tree.pack(fill='both', expand=True)
        for row in rows:
            tree.insert('', 'end', values=row)
        fields_page=ttk.Frame(book)
        book.add(fields_page, text='畫面名詞')
        text_widget=tk.Text(fields_page, wrap='word', padx=14, pady=12, font=('Microsoft JhengHei',11), relief='flat')
        field_scroll=ttk.Scrollbar(fields_page, orient='vertical', command=text_widget.yview)
        text_widget.configure(yscrollcommand=field_scroll.set)
        field_scroll.pack(side='right', fill='y')
        text_widget.pack(fill='both', expand=True)
        text_widget.insert('1.0',
            '環境資料（IOT A）：D1 mini 上傳的感測器與硬體狀態。\n\n'
            'AI 狀態上傳（IOT B）：電腦上傳活動推測、監控狀態與設定。\n\n'
            '資料編號：ThingSpeak 每筆資料的識別編號。最近成功編號是最後一次確認寫入的編號。\n\n'
            '距上次上傳：最新資料距伺服器參考時間的秒數；若時鐘不一致會標記無法確認。\n\n'
            '上傳時間 / 電腦讀取：雲端資料的時間戳記 / 電腦成功讀取的本機時間。\n\n'
            '光線原始值 / 空氣感測原始值：感測器讀值，並非 lux、ppm 或 AQI。\n\n'
            '聲音偵測：取樣區間是否曾觸發；未觸發不同於感測器斷線。光線提醒燈 / 聲音提醒燈 / 蜂鳴器：最近雲端取樣狀態，不一定代表此刻實體狀態。\n\n'
            '頭部上下及左右角度變化：相對校正基準的估算值。任一方向達門檻且持續達設定秒數將推測可能使用手機，不代表確實使用。\n\n'
            '等待重試：上一次寫入未獲確認，監控期間會依排程再次嘗試。')
        text_widget.config(state='disabled')
        ttk.Label(win, text='間隔為目前設定或 V4.2 韌體名目值；網路延遲可能使實際更新較慢。此選單僅供查看。', wraplength=580).pack(anchor='w', padx=16, pady=(2, 5))
        ttk.Button(win, text='關閉', command=win.destroy).pack(pady=(0, 12))

    def render_countdowns(self):
        now = time.monotonic()
        remain = max(0, math.ceil(LAPTOP_UPLOAD_INTERVAL_SECONDS-(now-self.last_laptop_upload_attempt)))
        uploading = self.upload_thread is not None and self.upload_thread.is_alive()
        if self.stopping and self.stop_sent:
            b = '正在同步停止狀態 / 整理報告'
        elif self.running or self.stopping:
            b = '正在上傳' if uploading else f'下次上傳 {remain} 秒' if remain else '準備上傳'
            if not uploading and self.laptop_upload_status == '等待重試':
                b = f'等待重試 | {b}'
        else:
            b = ('監控已停止 / 雲端尚未確認' if self.last_laptop_upload_ok is False else
                 '監控已停止' if self.last_laptop_upload_ok is True else '等待開始')
        if self.last_confirmed_laptop_entry is not None:
            b += f' | 最近成功編號 #{self.last_confirmed_laptop_entry}'
        self.cloud.config(text='IOT B · '+b,fg=self.warn if self.laptop_upload_status=='等待重試' else self.muted)
        self.set_timer(self.upload_timer,'上傳中' if uploading else '整理報告中' if self.stopping and self.stop_sent else f'{remain} 秒' if (self.running or self.stopping) and remain else '準備上傳' if self.running or self.stopping else '已暫停',remain if self.running or self.stopping else None)
        self.light_button.config(state='normal' if self.running and self.light_prep_until is None else 'disabled')

        if self.light_prep_until is not None:
            if not self.running:
                self.light_prep_until = None
                light = '亮度校正：已取消準備'
            elif now < self.light_prep_until:
                light = f'亮度校正：{math.ceil(self.light_prep_until-now)} 秒後送出請求；請就位並保持明亮'
            else:
                rev=max(int(time.time()),self.settings['revision']+1,(self.light_ack[0]+1 if self.light_ack else 1))
                self.settings.update(revision=rev,calibration=rev)
                self.light_prep_until=None
                self.save_settings()
                self.log('亮度校正：等待雲端傳送與 Arduino 確認')
                light='亮度校正：等待指令同步，請保持光線穩定'
        elif self.settings['calibration'] and (not self.light_ack or self.light_ack[1]<self.settings['calibration']):
            light='亮度校正：等待 Arduino 確認，請保持光線穩定' if self.running else '亮度校正：待下次監控同步'
        elif self.light_ack and self.light_ack[5]:
            light='亮度校正：Arduino 取樣中（約 3 秒，等待回報）'
        elif self.light_ack and self.light_ack[2]>0:
            light='亮度校正：最近一次已確認完成'
        else:
            light='亮度校正：等待有效基準'
        self.light_countdown.config(text=light)
        if self.light_settings_label is not None and self.light_settings_label.winfo_exists():
            self.light_settings_label.config(text=light)

    def update_light_info(self,f):
        try:
            parts=f.get('status','').split('_')
            if len(parts)!=7 or parts[0]!='L4': raise ValueError()
            rev,cal,base,on,off,busy=map(int,parts[1:]); self.light_ack=(rev,cal,base,on,off,busy)
            raw=float(f['field1']); ratio=f'{raw/base*100:.1f}%' if base>0 else '尚未校正'
            pending=rev<self.settings['revision'] or cal<self.settings['calibration']
            status='校正中' if busy else '等待套用' if pending else '已確認'
            self.light_info.config(text=f'光線校正：{status} | 基準 {base} | 相對亮度 {ratio}\nArduino 門檻：開 {on}% / 關 {off}%')
        except (ValueError,TypeError,KeyError,AttributeError): self.light_info.config(text='光線校正：尚未取得 V4 狀態')

    def environment_data_elapsed(self):
        base, received, source = self.env_timing
        return base + max(0.0, time.monotonic()-received), source

    def render_env(self):
        reading=self.env_thread is not None and self.env_thread.is_alive()
        read_left=max(0,math.ceil(LAPTOP_ENVIRONMENT_READ_INTERVAL_SECONDS-(time.monotonic()-self.last_environment_read_attempt))) if self.running else None
        self.set_timer(self.read_timer,'讀取中' if reading and self.running else (f'{read_left} 秒' if read_left else '準備讀取') if self.running else '已暫停',read_left)
        f=self.env_feed
        if not f or not self.running:
            status='等待重新讀取' if self.running and self.env_error else '等待環境資料' if self.running else '監控已停止' if f else '等待開始'
            self.env.config(text=status,fg=self.warn if self.running and self.env_error else self.muted)
            for label in (self.light_value,self.air_value): label.config(text='—',fg=self.fg)
            self.light_sub.config(text='等待資料' if self.running else '未啟動')
            self.air_sub.config(text='MQ135 原始值')
            self.light_progress['value']=0
            self.light_threshold.config(text='開始監控後顯示相對亮度')
            for label in (self.sound_state,self.light_led_state,self.sound_led_state,self.buzzer_state):
                label.config(text='未取得資料' if self.running else '未監控',fg=self.muted)
            self.set_timer(self.arduino_timer,'等待資料' if self.running else '—')
            self.last_update.config(text='最近環境資料：—')
            self.sample_note.config(text='硬體狀態為最近一次雲端取樣')
            self.detail_text.set(f'IOT A：{status}\nIOT B：最近成功編號 {self.last_confirmed_laptop_entry or "—"}')
            return
        t=datetime.fromisoformat(f['created_at'].replace('Z','+00:00'))
        elapsed,source=self.environment_data_elapsed()
        invalid_time=self.env_timing[0]<-CLOCK_TOLERANCE_SECONDS
        expired=elapsed>ENVIRONMENT_DATA_STALE_SECONDS
        current=not invalid_time and not expired
        status='時間待確認' if invalid_time else '資料過期' if expired else '資料有效'
        if self.env_error: status+=' · 重新讀取中'
        self.env.config(text=status,fg=self.ok if current and not self.env_error else self.warn)
        def val(field):
            value=f.get(field)
            return '—' if value is None or value=='' else str(value)
        for label,field in [(self.light_value,'field1'),(self.air_value,'field2')]:
            label.config(text=val(field),fg=self.fg if current else self.muted)
        try:
            if not self.light_ack or self.light_ack[2]<=0 or self.light_ack[5]: raise ValueError()
            ratio=float(f['field1'])*100/self.light_ack[2]
            if not math.isfinite(ratio) or ratio<0: raise ValueError()
            self.light_sub.config(text=f'相對亮度 {ratio:.0f}%'+(' · 舊資料' if not current else ''))
            self.light_progress['value']=min(100,ratio)
            self.light_threshold.config(text=f'開燈 {self.light_ack[3]}%以下 · 關燈 {self.light_ack[4]}%以上')
        except (ValueError,TypeError,KeyError,ZeroDivisionError):
            self.light_sub.config(text='原始值 · 等待校正')
            self.light_progress['value']=0
            self.light_threshold.config(text='亮度基準尚未確認')
        self.air_sub.config(text='MQ135 原始值'+(' · 舊資料' if not current else ''))
        def state(label,field,active,inactive):
            value=str(f.get(field))
            if not current: text,color='狀態待確認',self.warn
            elif value=='1': text,color=active,self.ok
            elif value=='0': text,color=inactive,self.muted
            else: text,color='未取得資料',self.muted
            label.config(text=text,fg=color)
        state(self.sound_state,'field3','有聲音事件','未觸發')
        state(self.light_led_state,'field4','已亮起','未亮起')
        state(self.sound_led_state,'field5','已亮起','未亮起')
        state(self.buzzer_state,'field6','已鳴響','未鳴響')
        self.sample_note.config(text='顯示最近雲端取樣；短暫的聲音、燈光及提示音可能未被記錄。')
        left=max(0,math.ceil(ARDUINO_ENVIRONMENT_UPLOAD_INTERVAL_SECONDS-max(0,elapsed))) if current else None
        self.set_timer(self.arduino_timer,f'{left} 秒' if left else '等待新資料',left)
        elapsed_text='無法確認' if invalid_time else f'{max(0,elapsed):.0f} 秒前'
        self.last_update.config(text=f'最近環境資料：{elapsed_text}')
        self.detail_text.set(f'IOT A：{status}\n資料編號：#{f.get("entry_id")}\n距上次上傳：{elapsed_text}（{source}）\n雲端上傳時間：{t.astimezone():%Y-%m-%d %H:%M:%S}\n電腦讀取時間：{self.env_read_at:%Y-%m-%d %H:%M:%S}\nIOT B 最近成功編號：{self.last_confirmed_laptop_entry or "—"}\n兩個時間使用不同來源；倒數及資料有效性依伺服器參考時間估算。')

    def read_env(self,session):
        try:
            r=requests.get(f'https://api.thingspeak.com/channels/{CHANNEL_ID}/feeds/last.json',params={'api_key':READ_API_KEY,'status':'true'},timeout=8)
            r.raise_for_status()
            received=time.monotonic()
            reference=datetime.now(timezone.utc)
            source='本機時間'
            try:
                server_time=parsedate_to_datetime(r.headers.get('Date',''))
                if server_time.tzinfo is not None:
                    reference=server_time.astimezone(timezone.utc)
                    source='HTTP 伺服器時間'
            except (ValueError, TypeError, OverflowError):
                pass
            self.env_queue.put((session,r.json(),None,(reference,received,source)))
        except Exception as e: self.env_queue.put((session,None,type(e).__name__,None))

    def release(self):
        self.running = False
        if self.job is not None:
            self.root.after_cancel(self.job)
            self.job = None
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        if self.pose is not None:
            self.pose.close()
            self.pose = None

    def maybe_upload(self, snapshot):
        if self.upload_thread is not None and self.upload_thread.is_alive():
            return False
        if time.monotonic() - self.last_laptop_upload_attempt < LAPTOP_UPLOAD_INTERVAL_SECONDS:
            return False
        self.last_laptop_upload_attempt = time.monotonic()
        self.upload_thread = threading.Thread(target=self.upload, args=(snapshot,self.settings.copy()), daemon=True)
        self.upload_thread.start()
        return True

    def upload(self, snapshot, settings):
        status, angle, count, active = snapshot
        data = {'api_key': WRITE_API_KEY_B, 'field1': status,
                'field3': count, 'field4': active}
        if settings['revision']:
            data.update(field5=settings['on'],field6=settings['off'],field7=settings['calibration'],field8=settings['revision'])
        if angle is not None:
            data['field2'] = round(angle, 2)
        try:
            r = requests.post('https://api.thingspeak.com/update', data=data, timeout=10)
            r.raise_for_status()
            entry = int(r.text.strip())
            if entry <= 0:
                raise ValueError('write rejected')
            self.cloud_results.put((active, True, entry))
        except Exception as e:
            self.cloud_results.put((active, False, None))

    def stop(self):
        self.accumulate(time.monotonic())
        self.log("結束監控")
        self.end = datetime.now(timezone.utc)
        self.release()
        self.light_prep_until = None
        self.stopping = True
        self.activity.config(text='本次監控已結束',fg=self.muted)
        self.pending_activity.config(text='')
        self.session_badge.config(text='整理報告中',fg=self.accent)
        self.camera_state.config(text='已關閉',fg=self.muted)
        self.head_button.config(state='disabled')
        self.light_button.config(state='disabled')
        self.camera.config(image='', text='攝影機已關閉', width=1, height=1)
        self.camera.image = None
        self.button.config(state='disabled', text='正在結束…')
        self.stop_sent = False
        self.send_stop()

    def send_stop(self):
        if not self.stop_sent:
            self.stop_sent = self.maybe_upload((3, None, self.count, 0))
            if not self.stop_sent:
                self.root.after(250, self.send_stop)

    def fetch(self, start, end, count, stop_ok):
        results = []
        for channel, key in [(CHANNEL_ID, READ_API_KEY), (CHANNEL_B, READ_API_KEY_B)]:
            try:
                r = requests.get(f'https://api.thingspeak.com/channels/{channel}/feeds.json', params={'api_key':key,'start':start.strftime('%Y-%m-%d %H:%M:%S'),'end':end.strftime('%Y-%m-%d %H:%M:%S'),'timezone':'Etc/UTC','results':8000}, timeout=20)
                r.raise_for_status()
                results.extend([r.json()['feeds'], None])
            except Exception as e:
                results.extend([[], type(e).__name__])
        self.results.put((start,end,count,*results,stop_ok))

    def poll(self):
        while not self.detect_queue.empty():
            session,objects,error=self.detect_queue.get_nowait()
            if session==self.session and self.running:
                self.objects=objects; self.object_time=time.monotonic() if not error else 0
                if error and getattr(self,'last_model_error',None)!=error:
                    self.log('YOLO 暫不可用：'+error,'warning'); self.last_model_error=error
        while not self.env_queue.empty():
            session,f,error,timing=self.env_queue.get_nowait()
            if session!=self.session or not self.running: continue
            if error:
                self.env_error=error; self.render_env(); continue
            try:
                t=datetime.fromisoformat(f['created_at'].replace('Z','+00:00'))
                if t.tzinfo is None: raise ValueError('missing timezone')
                reference, received, source=timing
                self.env_timing=((reference-t).total_seconds(),received,source)
                self.env_feed=f; self.env_error=None; self.env_read_at=datetime.now().astimezone()
                self.render_env()
                elapsed,_=self.environment_data_elapsed()
                if self.env_timing[0] < -CLOCK_TOLERANCE_SECONDS or elapsed>ENVIRONMENT_DATA_STALE_SECONDS: continue
                self.update_light_info(f)
                if f.get('entry_id')!=self.last_entry:
                    self.last_entry=f.get('entry_id')
                    if f.get('field3')=='1': self.log('雲端回報聲音事件（取樣區間）')
                    light=f.get('field1')
                    dark=bool(self.light_ack and self.light_ack[2]>0 and light is not None and float(light)*100<=self.light_ack[2]*self.light_ack[3])
                    if dark and not getattr(self,'was_dark',False): self.log('環境光線低於設定門檻')
                    self.was_dark=dark
            except (ValueError,TypeError,KeyError): self.env_error='資料格式異常'; self.render_env()
        while True:
            try:
                active, ok, msg = self.cloud_results.get_nowait()
            except queue.Empty:
                break
            self.laptop_upload_status = '已同步' if ok else '等待重試'
            self.last_laptop_upload_ok = ok
            if ok:
                self.last_confirmed_laptop_entry = msg
            if active == 0 and self.stopping:
                self.button.config(text='整理報告…')
                threading.Thread(target=self.fetch, args=(self.start,self.end,self.count,ok), daemon=True).start()
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            pass
        else:
            try:
                self.finish(*result)
            except Exception as e:
                messagebox.showerror('報告錯誤', str(e))
            finally:
                self.stopping = False
                self.button.config(state='normal', text='開始監控', bg='#2367CB')
                self.session_badge.config(text='已停止',fg=self.muted)
                if self.closing:
                    self.root.destroy()
                    return
        self.render_countdowns()
        self.render_env()
        self.root.after(INTERFACE_REFRESH_INTERVAL_MS, self.poll)

    def finish(self,start,end,count,feeds,error,feeds_b,error_b,stop_ok):
        folder=Path('reports')/start.astimezone().strftime('%Y%m%d_%H%M%S_%f')
        write_session_report(folder,start,end,self.durations,self.events,feeds,error,feeds_b,error_b,stop_ok)
        self.report_folder=folder.resolve()
        self.report_path.config(text='圖文報告已保存，可開啟查看')
        self.report_button.config(state='normal')
        self.log('報告已儲存')
        self.status.config(text='報告已儲存')

    def close(self):
        if self.running or self.stopping:
            self.closing = True
            if self.running:
                self.stop()
            return
        self.release()
        self.root.destroy()

if __name__ == '__main__':
    root = tk.Tk()
    if not configure_thingspeak():
        root.withdraw()
        messagebox.showerror('ThingSpeak 設定尚未完成', '請複製 python/config.example.json 為 python/config.json，填入兩個 Channel ID 及 API Key。')
        root.destroy()
        raise SystemExit(1)
    Monitor(root)
    root.mainloop()
