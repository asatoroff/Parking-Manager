import json, os, sys, uuid, socket, sqlite3, threading, urllib.request, urllib.error, secrets, subprocess, tempfile
import keyring
from mail_service import MailReceiver, SERVICE_NAME, configure_mail_keyring
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tkinter as tk
import calendar
from tkinter import ttk, messagebox, simpledialog

APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
if sys.platform == 'win32':
    DATA_DIR = os.path.join(os.environ.get('PROGRAMDATA', os.path.expanduser('~')), 'ParkingManager')
    USER_CONFIG_DIR = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'ParkingManager')
else:
    DATA_DIR = os.path.join(os.path.expanduser('~'), '.local', 'share', 'ParkingManager')
    USER_CONFIG_DIR = os.path.join(os.path.expanduser('~'), '.config', 'ParkingManager')
os.makedirs(DATA_DIR, exist_ok=True); os.makedirs(USER_CONFIG_DIR, exist_ok=True)
DB_PATH=os.path.join(DATA_DIR,'parking_data.sqlite3')
CONFIG_PATH=os.path.join(USER_CONFIG_DIR,'client_config.json')
RESOURCE_DIR=getattr(sys,'_MEIPASS',APP_DIR); ASSET_DIR=os.path.join(RESOURCE_DIR,'assets')
PORT=8765
APP_VERSION='1.1.3'
GITHUB_RELEASE_API='https://api.github.com/repos/asatoroff/Parking-Manager/releases/latest'

class Store:
    def __init__(self,path):
        self.conn=sqlite3.connect(path,check_same_thread=False); self.lock=threading.RLock()
        with self.lock:
            self.conn.execute('CREATE TABLE IF NOT EXISTS requests (id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
            self.conn.execute('CREATE TABLE IF NOT EXISTS mail_processed (uid TEXT PRIMARY KEY, subject TEXT, sender TEXT, status TEXT, processed_at TEXT)')
            self.conn.execute('CREATE TABLE IF NOT EXISTS app_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            self.conn.commit()
    def all(self):
        with self.lock: rows=self.conn.execute('SELECT payload FROM requests').fetchall()
        return [json.loads(x[0]) for x in rows]
    def save(self,item):
        with self.lock: self.conn.execute('INSERT OR REPLACE INTO requests(id,payload) VALUES(?,?)',(item['id'],json.dumps(item,ensure_ascii=False))); self.conn.commit()
    def delete(self,rid):
        with self.lock: self.conn.execute('DELETE FROM requests WHERE id=?',(rid,)); self.conn.commit()
    def get_meta(self, key):
        with self.lock:
            row=self.conn.execute('SELECT value FROM app_meta WHERE key=?',(key,)).fetchone()
            return row[0] if row else None
    def set_meta(self, key, value):
        with self.lock:
            self.conn.execute('INSERT OR REPLACE INTO app_meta(key,value) VALUES(?,?)',(key,str(value)))
            self.conn.commit()
    def prune_archive(self, months=3):
        today=date.today(); month=today.month-3; year=today.year
        while month<=0: month+=12; year-=1
        import calendar as _calendar
        cutoff=date(year,month,min(today.day,_calendar.monthrange(year,month)[1])).isoformat()
        with self.lock:
            rows=self.conn.execute('SELECT id,payload FROM requests').fetchall()
            expired=[]
            for rid,payload in rows:
                try:
                    item=json.loads(payload)
                    if item.get('to') and item.get('to') < cutoff: expired.append((rid,))
                except Exception: continue
            if expired: self.conn.executemany('DELETE FROM requests WHERE id=?',expired)
            self.conn.execute('DELETE FROM mail_processed WHERE processed_at < ?',(datetime.combine(date.fromisoformat(cutoff),datetime.min.time()).isoformat(timespec='seconds'),))
            self.conn.commit()
            return len(expired)
    def mail_processed(self, uid):
        with self.lock: return self.conn.execute('SELECT 1 FROM mail_processed WHERE uid=?',(str(uid),)).fetchone() is not None
    def mark_mail_processed(self, uid, subject, sender, status):
        with self.lock:
            self.conn.execute('INSERT OR REPLACE INTO mail_processed(uid,subject,sender,status,processed_at) VALUES(?,?,?,?,?)',(str(uid),subject,sender,status,datetime.now().isoformat(timespec='seconds')))
            self.conn.commit()

class ApiServer:
    def __init__(self,store,key): self.store,self.key,self.http=store,key,None
    def start(self):
        outer=self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*a): pass
            def send(self,code,obj):
                raw=json.dumps(obj,ensure_ascii=False).encode(); self.send_response(code); self.send_header('Content-Type','application/json; charset=utf-8'); self.send_header('Content-Length',str(len(raw))); self.end_headers(); self.wfile.write(raw)
            def authorized(self): return self.headers.get('X-Access-Key')==outer.key
            def do_GET(self):
                if not self.authorized(): return self.send(403,{'error':'Неверный код доступа'})
                if self.path=='/api/state': return self.send(200,{'requests':outer.store.all(),'server_time':datetime.now().isoformat(timespec='seconds')})
                self.send(404,{})
            def do_POST(self):
                if not self.authorized(): return self.send(403,{'error':'Неверный код доступа'})
                try: data=json.loads(self.rfile.read(int(self.headers.get('Content-Length','0'))))
                except Exception: return self.send(400,{'error':'Некорректный JSON'})
                if self.path=='/api/save': outer.store.save(data); return self.send(200,{'ok':True})
                if self.path=='/api/delete': outer.store.delete(str(data.get('id',''))); return self.send(200,{'ok':True})
                self.send(404,{})
        self.http=ThreadingHTTPServer(('0.0.0.0',PORT),Handler)
        threading.Thread(target=self.http.serve_forever,daemon=True).start()

class RemoteStore:
    def __init__(self,host,key): self.base='http://'+host+':'+str(PORT); self.key=key
    def call(self,path,data=None):
        raw=None if data is None else json.dumps(data,ensure_ascii=False).encode()
        req=urllib.request.Request(self.base+path,data=raw,headers={'X-Access-Key':self.key,'Content-Type':'application/json'},method='GET' if data is None else 'POST')
        with urllib.request.urlopen(req,timeout=3) as r: return json.loads(r.read().decode())
    def all(self): return self.call('/api/state')['requests']
    def save(self,item): self.call('/api/save',item)
    def delete(self,rid): self.call('/api/delete',{'id':rid})

class CalendarPopup(tk.Toplevel):
    def __init__(self, parent, variable):
        super().__init__(parent)
        self.variable = variable
        try:
            selected = date.fromisoformat(variable.get())
        except Exception:
            selected = date.today()
        self.year, self.month = selected.year, selected.month
        self.title("Выбор даты")
        self.resizable(False, False)
        self.transient(parent)
        self.configure(bg="#f3f5f8")
        self.grab_set()
        outer = ttk.Frame(self, padding=7)
        outer.pack(fill="both", expand=True)
        nav = ttk.Frame(outer)
        nav.pack(fill="x", pady=(0, 4))
        ttk.Button(nav, text="‹", width=2, command=lambda: self.shift(-1)).pack(side="left")
        self.caption = ttk.Label(nav, text="", font=("Segoe UI", 9, "bold"))
        self.caption.pack(side="left", expand=True)
        ttk.Button(nav, text="›", width=2, command=lambda: self.shift(1)).pack(side="right")
        self.days = ttk.Frame(outer)
        self.days.pack()
        self.draw()

    def shift(self, delta):
        self.month += delta
        if self.month < 1:
            self.month, self.year = 12, self.year - 1
        elif self.month > 12:
            self.month, self.year = 1, self.year + 1
        self.draw()

    def choose(self, day):
        self.variable.set(date(self.year, self.month, day).isoformat())
        self.destroy()

    def draw(self):
        for widget in self.days.winfo_children():
            widget.destroy()
        month_names = ("", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
                       "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь")
        today = date.today()
        self.caption.configure(text=f"{month_names[self.month]} {self.year}")
        for col, name in enumerate(("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")):
            weekend = col >= 5
            tk.Label(
                self.days, text=name, width=3, anchor="center",
                bg="#fce8e8" if weekend else "#e8edf3",
                fg="#a33b45" if weekend else "#526174",
                font=("Segoe UI", 8, "bold"), padx=0, pady=2
            ).grid(row=0, column=col, padx=1, pady=1, sticky="nsew")
        for row, week in enumerate(calendar.monthcalendar(self.year, self.month), 1):
            for col, day in enumerate(week):
                if not day:
                    tk.Label(self.days, text="", width=3, bg="#f3f5f8").grid(
                        row=row, column=col, padx=1, pady=1
                    )
                    continue
                is_today = (self.year, self.month, day) == (today.year, today.month, today.day)
                weekend = col >= 5
                bg = "#2563a6" if is_today else "#fce8e8" if weekend else "#ffffff"
                fg = "#ffffff" if is_today else "#a33b45" if weekend else "#263445"
                button = tk.Button(
                    self.days, text=str(day), width=3, height=1,
                    font=("Segoe UI", 8, "bold" if is_today else "normal"),
                    bg=bg, fg=fg, activebackground="#d8e8f8",
                    activeforeground="#1f2d3d", relief="flat",
                    bd=0, highlightthickness=1,
                    highlightbackground="#d7dee8", highlightcolor="#2563a6",
                    padx=0, pady=2, cursor="hand2",
                    command=lambda d=day: self.choose(d)
                )
                button.grid(row=row, column=col, padx=1, pady=1)
        tk.Button(
            self.days, text="Сегодня", font=("Segoe UI", 8, "bold"),
            bg="#e8edf3", fg="#2563a6", relief="flat", bd=0,
            padx=5, pady=3, cursor="hand2", command=self.today
        ).grid(row=7, column=0, columnspan=7, sticky="ew", pady=(4, 0))

    def today(self):
        self.variable.set(date.today().isoformat())
        self.destroy()


class RequestDialog(tk.Toplevel):
    def __init__(self,app,item=None,spot=None):
        super().__init__(app); self.app=app; self.item=item or {}; self.title('Заявка на парковку'); self.geometry('500x700'); self.minsize(480,650); self.resizable(True,True); self.configure(bg='#f3f5f8'); self.transient(app); self.grab_set()
        fields=[('Компания','company'),('ФИО','person'),('Госномер','plate'),('Марка / модель','car'),('Парковочное место','spot'),('Дата начала','from'),('Дата окончания','to')]
        self.vars={}; wrap=ttk.Frame(self,padding=18); wrap.pack(fill='both',expand=True); ttk.Label(wrap,text='Карточка заявки',font=('Segoe UI',16,'bold')).pack(anchor='w',pady=(0,12))
        for label,key in fields:
            ttk.Label(wrap,text=label).pack(anchor='w')
            default=spot if key=='spot' and spot else date.today().isoformat() if key in ('from','to') else ''
            v=tk.StringVar(value=str(self.item.get(key,default))); fieldrow=ttk.Frame(wrap); fieldrow.pack(fill='x',pady=(2,8)); entry=ttk.Entry(fieldrow,textvariable=v); entry.pack(side='left',fill='x',expand=True); self._bind_clipboard(entry); self.vars[key]=v
            if key in ('from','to'): ttk.Button(fieldrow,text='▦',width=3,command=lambda x=v:CalendarPopup(self,x)).pack(side='left',padx=(5,0))
        ttk.Label(wrap,text='Тип заявки').pack(anchor='w'); self.vars['kind']=tk.StringVar(value=self.item.get('kind','Ручная'))
        ttk.Combobox(wrap,textvariable=self.vars['kind'],values=['Ручная','Индивидуальная из письма','Табличная из письма'],state='readonly').pack(fill='x',pady=(2,12))
        row=ttk.Frame(wrap); row.pack(fill='x',pady=8); ttk.Button(row,text='Подтвердить',command=self.save).pack(side='left'); ttk.Button(row,text='Отмена',command=self.destroy).pack(side='left',padx=8)
        if item: ttk.Button(row,text='Удалить',command=self.delete).pack(side='right')
    @staticmethod
    def _bind_clipboard(widget):
        def paste(event=None):
            try:
                value = widget.clipboard_get()
                try:
                    start = widget.index("sel.first")
                    end = widget.index("sel.last")
                    widget.delete(start, end)
                    widget.insert(start, value)
                except tk.TclError:
                    widget.insert("insert", value)
                return "break"
            except tk.TclError:
                widget.bell()
                return "break"

        def copy(event=None):
            try:
                value = widget.selection_get()
                widget.clipboard_clear()
                widget.clipboard_append(value)
            except tk.TclError:
                pass
            return "break"

        def cut(event=None):
            copy()
            try:
                widget.delete("sel.first", "sel.last")
            except tk.TclError:
                pass
            return "break"

        def select_all(event=None):
            widget.selection_range(0, "end")
            widget.icursor("end")
            return "break"

        widget.bind("<Control-v>", paste)
        widget.bind("<Control-V>", paste)
        widget.bind("<Shift-Insert>", paste)
        widget.bind("<Control-c>", copy)
        widget.bind("<Control-C>", copy)
        widget.bind("<Control-x>", cut)
        widget.bind("<Control-X>", cut)
        widget.bind("<Control-a>", select_all)
        widget.bind("<Control-A>", select_all)

    def save(self):
        try: spot=int(self.vars['spot'].get()); start=date.fromisoformat(self.vars['from'].get().strip()); end=date.fromisoformat(self.vars['to'].get().strip())
        except Exception: messagebox.showerror('Ошибка','Проверьте номер места и даты в формате ГГГГ-ММ-ДД.'); return
        if not (1<=spot<=256) or end<start:
            messagebox.showerror('Ошибка','Этаж −1: места 1–111; этаж −2: места 112–256.'); return
        d={k:v.get().strip() for k,v in self.vars.items()}; d.update(id=self.item.get('id') or str(uuid.uuid4()),spot=spot,plate=d['plate'].upper(),arrivedDates=self.item.get('arrivedDates',[]),arrivalTimes=self.item.get('arrivalTimes',{}))
        if not d['company'] or not d['person'] or not d['plate']: messagebox.showerror('Ошибка','Заполните компанию, ФИО и госномер.'); return
        try:
            overlaps=[x for x in self.app.requests if x.get('id')!=d['id'] and int(x.get('spot',0))==spot and x.get('from','')<=d['to'] and x.get('to','')>=d['from']]
            if overlaps and not messagebox.askyesno('Возможный конфликт','На это место уже есть заявка на пересекающиеся даты. Сохранить?'): return
            self.app.store.save(d); self.app.refresh(); self.destroy()
        except Exception as e: messagebox.showerror('Связь с сервером',str(e))
    def delete(self):
        if messagebox.askyesno('Удаление','Удалить эту заявку?'):
            try: self.app.store.delete(self.item['id']); self.app.refresh(); self.destroy()
            except Exception as e: messagebox.showerror('Связь с сервером',str(e))

class App(tk.Tk):
    def __init__(self,store,role,host_info=''):
        super().__init__(); self.store=store; self.role=role; self.host_info=host_info; self.requests=[]
        try: self.store.prune_archive(3)
        except Exception: pass
        self.title('Parking Manager · МФК «Россо Рива»'); self.geometry('1180x780');
        try:
            self.app_icon=tk.PhotoImage(file=os.path.join(ASSET_DIR,'logo.png'))
            self.iconphoto(True,self.app_icon)
        except Exception: self.app_icon=None
        self.minsize(850,600); self.configure(bg='#f3f5f8')
        self.style=ttk.Style(self); self.style.theme_use('clam'); self.style.configure('.',font=('Segoe UI',10),background='#f3f5f8',foreground='#263445'); self.style.configure('TFrame',background='#f3f5f8'); self.style.configure('TLabel',background='#f3f5f8',foreground='#263445'); self.style.configure('TButton',padding=8,background='#ffffff',foreground='#263445',bordercolor='#dce2ea'); self.style.map('TButton',background=[('active','#eaf0f6')]); self.style.configure('Title.TLabel',font=('Segoe UI',19,'bold'),background='#f3f5f8',foreground='#1f2d3d'); self.style.configure('Section.TLabel',font=('Segoe UI',10),background='#f3f5f8',foreground='#718096'); self.style.configure('Accent.TButton',padding=(12,9),font=('Segoe UI',10,'bold'),background='#2563a6',foreground='#ffffff'); self.style.map('Accent.TButton',background=[('active','#1d4f86')],foreground=[('active','#ffffff')]); self.style.configure('TCombobox',padding=6,fieldbackground='#ffffff',background='#ffffff',foreground='#263445'); self.style.configure('TEntry',padding=6,fieldbackground='#ffffff',foreground='#263445'); self.style.configure('TLabelframe',background='#ffffff',bordercolor='#dce2ea',relief='solid'); self.style.configure('TLabelframe.Label',background='#ffffff',foreground='#526174',font=('Segoe UI',9,'bold')); self.style.configure('Treeview',background='#ffffff',fieldbackground='#ffffff',foreground='#263445'); self.style.configure('Vertical.TScrollbar',background='#e7ebf0',troughcolor='#f3f5f8')
        self.build(); self.refresh(); self.after(3500,self.poll); self.after(8000,lambda:self.check_for_updates(silent=True))
    def build(self):
        top=ttk.Frame(self,padding=(18,10,18,10)); top.pack(fill='x')
        try:
            self.brand_logo=tk.PhotoImage(file=os.path.join(ASSET_DIR,'logo.png'))
            ttk.Label(top,image=self.brand_logo).pack(side='left',padx=(0,12))
        except Exception: self.brand_logo=None
        brand=ttk.Frame(top); brand.pack(side='left'); ttk.Label(brand,text='PARKING MANAGER',style='Title.TLabel').pack(anchor='w'); ttk.Label(brand,text='МФК «Россо Рива» · управление парковкой',style='Section.TLabel').pack(anchor='w',pady=(2,0))
        self.conn_label=ttk.Label(top,text=('● СЕРВЕР · '+self.host_info) if self.role=='host' else '● КЛИЕНТ · подключён'); self.conn_label.pack(side='right',padx=8)
        controls=ttk.Frame(self,padding=(18,4,18,12)); controls.pack(fill='x')
        filters=ttk.LabelFrame(controls,text='Фильтры и поиск',padding=(10,8)); filters.pack(side='left',fill='x',expand=True)
        self.floor=tk.StringVar(value='Все этажи'); ttk.Label(filters,text='Этаж').grid(row=0,column=0,sticky='w',padx=(0,5)); ttk.Combobox(filters,textvariable=self.floor,values=['Все этажи','−1 этаж','−2 этаж'],state='readonly',width=13).grid(row=0,column=1,sticky='w',padx=(0,14))
        self.day=tk.StringVar(value=date.today().isoformat()); ttk.Label(filters,text='Дата').grid(row=0,column=2,sticky='w',padx=(0,5)); datebox=ttk.Frame(filters); datebox.grid(row=0,column=3,sticky='w',padx=(0,14)); ttk.Entry(datebox,textvariable=self.day,width=11).pack(side='left'); ttk.Button(datebox,text='▦',width=3,command=lambda:CalendarPopup(self,self.day)).pack(side='left',padx=(4,0))
        self.plate_search=tk.StringVar(); ttk.Label(filters,text='Госномер').grid(row=0,column=4,sticky='w',padx=(0,5)); plate_entry=ttk.Entry(filters,textvariable=self.plate_search,width=16); plate_entry.grid(row=0,column=5,sticky='w',padx=(0,12)); plate_entry.bind('<Escape>',lambda e:self.plate_search.set(''))
        self.company_filter=tk.StringVar(value='Все компании'); ttk.Label(filters,text='Компания').grid(row=1,column=0,sticky='w',padx=(0,5),pady=(8,0)); self.company_combo=ttk.Combobox(filters,textvariable=self.company_filter,values=['Все компании'],state='readonly',width=25); self.company_combo.grid(row=1,column=1,columnspan=2,sticky='w',pady=(8,0)); self.company_combo.bind('<<ComboboxSelected>>',lambda e:self.render())
        self.search=tk.StringVar(); ttk.Label(filters,text='ФИО / место').grid(row=1,column=3,sticky='e',padx=(8,5),pady=(8,0)); general_entry=ttk.Entry(filters,textvariable=self.search,width=24); general_entry.grid(row=1,column=4,columnspan=2,sticky='ew',pady=(8,0)); general_entry.bind('<Escape>',lambda e:self.search.set('')); filters.columnconfigure(5,weight=1)
        actions=ttk.Frame(controls); actions.pack(side='right',padx=(12,0),fill='y'); ttk.Button(actions,text='↻ Проверить обновления',command=lambda:self.check_for_updates(silent=False)).pack(fill='x',pady=(0,7)); ttk.Button(actions,text='＋ Добавить заявку',style='Accent.TButton',command=lambda:RequestDialog(self,spot=1 if self.floor.get()!='−2 этаж' else 112)).pack(fill='x',pady=(0,7))
        ttk.Button(actions,text='✓ Закрыть текущие заявки',command=self.close_current_requests).pack(fill='x',pady=(0,7))
        ttk.Button(actions,text='↶ Восстановить закрытые за день',command=self.restore_closed_requests).pack(fill='x',pady=(0,7))
        if self.role == 'host':
            self.mail_check_button=ttk.Button(actions,text='↻ Проверить почту',command=self.mail_check_now); self.mail_check_button.pack(fill='x',pady=(0,7)); ttk.Button(actions,text='✉ Настройки почты',command=self.mail_settings).pack(fill='x')
        legend=ttk.Frame(self,padding=(14,0,14,10)); legend.pack(fill='x')
        for c,t in [('#238b62','Есть заявка'),('#d4a72c','Машина приехала'),('#bd4652','Конфликт')]: tk.Label(legend,text='  '+t+'  ',bg=c,fg='white',font=('Segoe UI',9,'bold'),padx=6,pady=4).pack(side='left',padx=(0,8))
        body=ttk.Frame(self,padding=(12,0,12,12)); body.pack(fill='both',expand=True); self.canvas=tk.Canvas(body,bg='#f3f5f8',highlightthickness=0)
        sb=ttk.Scrollbar(body,orient='vertical',command=self.canvas.yview); self.canvas.configure(yscrollcommand=sb.set); sb.pack(side='right',fill='y'); self.canvas.pack(side='left',fill='both',expand=True)
        self.gridframe=ttk.Frame(self.canvas,padding=10); self.win=self.canvas.create_window((0,0),window=self.gridframe,anchor='nw'); self.gridframe.bind('<Configure>',lambda e:self.canvas.configure(scrollregion=self.canvas.bbox('all'))); self.canvas.bind('<Configure>',lambda e:self.canvas.itemconfigure(self.win,width=e.width))
        foot=ttk.Frame(self,padding=10); foot.pack(fill='x'); ttk.Button(foot,text='Справочная схема этажа',command=self.show_map).pack(side='left'); self.summary=ttk.Label(foot,text='',font=('Segoe UI',9,'bold')); self.summary.pack(side='right')
        self.mail_status=ttk.Label(foot,text='Почта: не настроена'); self.mail_status.pack(side='left',padx=14)
        self.mail_receiver = MailReceiver(self.store, CONFIG_PATH, self._mail_status) if self.role == 'host' else None
        if self.mail_receiver: self.after(5000, self.mail_tick)
        for v in (self.floor,self.day,self.search,self.plate_search,self.company_filter): v.trace_add('write',lambda *a:self.render())
    def _mail_status(self, text):
        try: self.after(0, lambda: self.mail_status.configure(text='Почта: '+text))
        except Exception: pass
    def mail_settings(self):
        cfg = {}
        try:
            with open(CONFIG_PATH, encoding='utf-8') as f: cfg=json.load(f)
        except Exception: pass
        win=tk.Toplevel(self); win.title('Настройки Mail.ru'); win.geometry('500x430'); win.configure(bg='#f3f5f8'); win.transient(self); win.grab_set()
        frm=ttk.Frame(win,padding=18); frm.pack(fill='both',expand=True)
        ttk.Label(frm,text='Подключение почты Mail.ru',font=('Segoe UI',15,'bold')).pack(anchor='w',pady=(0,12))
        fields=[('Адрес почты','mail_address',cfg.get('mail_address','')),('Пароль приложения','password',''),('IMAP-сервер','imap_host',cfg.get('imap_host','imap.mail.ru')),('Порт','imap_port',str(cfg.get('imap_port',993))),('Папка','mailbox',cfg.get('mailbox','INBOX'))]
        vars={}
        for label,key,value in fields:
            ttk.Label(frm,text=label).pack(anchor='w'); v=tk.StringVar(value=value); ttk.Entry(frm,textvariable=v,show='•' if key=='password' else '').pack(fill='x',pady=(2,8)); vars[key]=v
        ttk.Label(frm,text='Пароль хранится в защищённом хранилище Windows, а не в файле настроек.',wraplength=450).pack(anchor='w',pady=6)
        def save():
            address=vars['mail_address'].get().strip(); password=vars['password'].get().strip()
            if not address: messagebox.showerror('Почта','Укажите полный адрес почты.'); return
            try: port=int(vars['imap_port'].get())
            except ValueError: messagebox.showerror('Почта','Порт должен быть числом.'); return
            cfg.update(mail_address=address,imap_host=vars['imap_host'].get().strip() or 'imap.mail.ru',imap_port=port,mailbox=vars['mailbox'].get().strip() or 'INBOX')
            try:
                if password:
                    configure_mail_keyring()
                    keyring.set_password(SERVICE_NAME,address,password)
                    saved_password = keyring.get_password(SERVICE_NAME,address)
                    if saved_password != password:
                        raise RuntimeError("Windows не подтвердил сохранение пароля в хранилище учётных данных.")
                with open(CONFIG_PATH,'w',encoding='utf-8') as f: json.dump(cfg,f,ensure_ascii=False,indent=2)
                win.destroy(); self._mail_status('настроена · проверка каждые 2 минуты'); self.mail_check_now()
            except Exception as e: messagebox.showerror('Почта',str(e))
        row=ttk.Frame(frm); row.pack(fill='x',pady=12); ttk.Button(row,text='Сохранить и проверить',command=save).pack(side='left'); ttk.Button(row,text='Закрыть',command=win.destroy).pack(side='right')
    def mail_check_now(self, manual=True):
        if not self.mail_receiver: return
        if manual and self.mail_check_button.instate(['disabled']): return
        if manual:
            self.mail_check_button.configure(state='disabled',text='Проверяю почту…')
        def worker():
            result=self.mail_receiver.check()
            try:
                self.after(0,lambda:self._mail_check_finished(result,manual))
            except Exception:
                pass
        threading.Thread(target=worker,daemon=True).start()
    def _mail_check_finished(self, result, manual=True):
        if manual and hasattr(self,'mail_check_button'):
            self.mail_check_button.configure(state='normal',text='↻ Проверить почту')
        if result.get('added',0):
            self.refresh()
        if not manual:
            return
        if result.get('error'):
            messagebox.showwarning('Проверка почты', 'Не удалось проверить почту.\\n'+str(result['error']))
        elif result.get('message') == 'Почта не настроена':
            messagebox.showwarning('Проверка почты','Сначала настройте почтовый ящик через кнопку «Почта».')
        elif result.get('added',0):
            messagebox.showinfo('Проверка почты', f"Проверка завершена. Добавлено заявок: {result['added']}.")
        else:
            messagebox.showinfo('Проверка почты','Новых заявок не найдено.')
    def mail_tick(self):
        if self.mail_receiver:
            self.mail_check_now(manual=False); self.after(120000,self.mail_tick)
    def current(self):
        try: return date.fromisoformat(self.day.get()).isoformat()
        except Exception: return date.today().isoformat()
    def active(self,r): return not r.get('closed_at') and r.get('from','')<=self.current()<=r.get('to','')
    @staticmethod
    def normalize_plate(value):
        text=''.join(ch for ch in str(value).upper() if ch.isalnum())
        # Поддержка визуально похожих латинских букв в российских госномерах.
        return text.translate(str.maketrans({'A':'А','B':'В','C':'С','E':'Е','H':'Н','K':'К','M':'М','O':'О','P':'Р','T':'Т','X':'Х'}))
    def arrived(self,r): return self.current() in r.get('arrivedDates',[])
    def refresh(self):
        try:
            new_requests = self.store.all()
            old_signature = getattr(self, "_requests_signature", None)
            new_signature = json.dumps(new_requests, ensure_ascii=False, sort_keys=True, default=str)
            data_changed = new_signature != old_signature
            self.requests = new_requests
            self._requests_signature = new_signature

            companies = sorted(
                {str(r.get("company", "")).strip() for r in self.requests if str(r.get("company", "")).strip()},
                key=str.casefold
            )
            values = ["Все компании"] + companies
            current = self.company_filter.get() if hasattr(self, "company_filter") else "Все компании"
            if tuple(self.company_combo.cget("values")) != tuple(values):
                self.company_combo.configure(values=values)
            if current not in values:
                self.company_filter.set("Все компании")

            self.conn_label.configure(
                text=("СЕРВЕР · " + self.host_info)
                if self.role == "host"
                else "КЛИЕНТ · подключён"
            )
            # Do not destroy/recreate parking tiles on every network poll.
            # Re-render only when database contents actually changed.
            if data_changed:
                self.render()
        except Exception:
            self.conn_label.configure(text="НЕТ СВЯЗИ С СЕРВЕРОМ")
    def poll(self): self.refresh(); self.after(3500,self.poll)
    def render(self):
        if not hasattr(self,'gridframe'): return
        for w in self.gridframe.winfo_children(): w.destroy()
        groups={}; q=self.search.get().lower().strip(); plate_q=self.normalize_plate(self.plate_search.get())
        for r in self.requests:
            if not self.active(r): continue
            n=int(r.get('spot',0)); f='−1 этаж' if n<=111 else '−2 этаж'
            if self.floor.get()!='Все этажи' and self.floor.get()!=f: continue
            if q and not any(q in str(r.get(k,'')).lower() for k in ('spot','person','plate','company','car')): continue
            if plate_q and plate_q not in self.normalize_plate(r.get('plate','')): continue
            selected_company=self.company_filter.get() if hasattr(self,'company_filter') else 'Все компании'
            if selected_company!='Все компании' and str(r.get('company','')).strip()!=selected_company: continue
            groups.setdefault(n,[]).append(r)
        columns=5
        for col in range(columns): self.gridframe.columnconfigure(col,weight=1)
        if not groups:
            ttk.Label(self.gridframe,text='На выбранную дату заявок не найдено.',font=('Segoe UI',14)).grid(row=0,column=0,sticky='w',pady=30)
            self.summary.configure(text='Мест с заявками: 0 · свободные места скрыты')
            return
        for i,(n,rs) in enumerate(sorted(groups.items())):
            conflict=len(rs)>1; arrived=any(self.arrived(r) for r in rs)
            color='#fcebed' if conflict else '#fff6df' if arrived else '#e8f5ee'
            accent='#c64b58' if conflict else '#d5a32e' if arrived else '#2e9469'
            card=tk.Frame(self.gridframe,bg='#ffffff',width=190,height=124,highlightthickness=1,highlightbackground='#dce3eb',bd=0)
            card.grid(row=i//columns,column=i%columns,padx=7,pady=7,sticky='n')
            card.grid_propagate(False)
            stripe=tk.Frame(card,bg=accent,height=5); stripe.pack(fill='x')
            number=tk.Label(card,text=f'№ {n}',bg='#ffffff',fg='#1f2d3d',font=('Segoe UI',20,'bold'),anchor='w')
            number.pack(fill='x',padx=12,pady=(7,1))
            display=rs[0]
            company=str(display.get('company_short') or display.get('company','')).strip() or 'Компания не указана'
            company=company if len(company)<=24 else company[:21].rstrip()+'…'
            car=str(display.get('car','')).strip() or 'Автомобиль не указан'
            plate=str(display.get('plate','')).strip() or 'Номер не указан'
            for value in (company,car,plate):
                label=tk.Label(card,text=value,bg='#ffffff',fg='#586779',font=('Segoe UI',9),anchor='w',justify='left',wraplength=166)
                label.pack(fill='x',padx=12)
            if conflict:
                badge=tk.Label(card,text='КОНФЛИКТ',bg='#fcebed',fg='#a83240',font=('Segoe UI',8,'bold'))
                badge.place(relx=1.0,rely=1.0,x=-8,y=-5,anchor='se')
            elif arrived:
                badge=tk.Label(card,text='ПРИЕХАЛ',bg='#fff2cf',fg='#8a6415',font=('Segoe UI',8,'bold'))
                badge.place(relx=1.0,rely=1.0,x=-8,y=-5,anchor='se')
            callback=lambda x=n,y=rs:self.details(x,y)
            for widget in (card,*card.winfo_children()):
                widget.bind('<Button-1>',lambda e,cb=callback:cb())
                widget.configure(cursor='hand2')
        self.summary.configure(text=f'Мест с заявками: {len(groups)} · заявок: {sum(map(len,groups.values()))} · свободные места скрыты')


    @staticmethod
    def _version_tuple(value):
        try: return tuple(int(part) for part in str(value).strip().lstrip('v').split('.'))
        except Exception: return (0,)

    def check_for_updates(self, silent=False):
        if sys.platform != 'win32':
            if not silent: messagebox.showinfo('Обновления', 'Автоматическая установка обновлений доступна в Windows.')
            return
        def worker():
            try:
                req=urllib.request.Request(GITHUB_RELEASE_API,headers={'User-Agent':'ParkingManager-Updater','Accept':'application/vnd.github+json'})
                with urllib.request.urlopen(req,timeout=15) as response:
                    release=json.loads(response.read().decode('utf-8'))
                latest=str(release.get('tag_name','')).lstrip('v')
                if not latest or self._version_tuple(latest) <= self._version_tuple(APP_VERSION):
                    if not silent: self.after(0,lambda:messagebox.showinfo('Обновления',f'Установлена актуальная версия {APP_VERSION}.',parent=self))
                    return
                assets=release.get('assets',[])
                asset=next((a for a in assets if a.get('name')=='ParkingManager-Setup.exe'),None)
                if not asset: raise RuntimeError('В релизе нет установщика ParkingManager-Setup.exe')
                def ask():
                    if not messagebox.askyesno('Доступно обновление',f'Доступна версия {latest}. Установлена версия {APP_VERSION}.\\n\\nСкачать и установить обновление сейчас?',parent=self): return
                    threading.Thread(target=self._download_and_install_update,args=(asset['browser_download_url'],latest),daemon=True).start()
                self.after(0,ask)
            except Exception as exc:
                if not silent: self.after(0,lambda:messagebox.showwarning('Проверка обновлений',str(exc),parent=self))

        threading.Thread(target=worker,daemon=True).start()

    def _download_and_install_update(self, url, version):
        try:
            request=urllib.request.Request(url,headers={'User-Agent':'ParkingManager-Updater'})
            with urllib.request.urlopen(request,timeout=60) as response:
                data=response.read()
            if not data or len(data)<1024*100: raise RuntimeError('Скачанный установщик выглядит неполным.')
            installer=os.path.join(tempfile.gettempdir(),f'ParkingManager-Setup-{version}.exe')
            with open(installer,'wb') as output: output.write(data)
            subprocess.Popen([installer,'/CLOSEAPPLICATIONS','/RESTARTAPPLICATIONS'])
            self.after(0,self.destroy)
        except Exception as exc:
            self.after(0,lambda:messagebox.showerror('Установка обновления',str(exc),parent=self))

    def close_current_requests(self):
        day=self.current()
        current=[r for r in self.requests if self.active(r) and r.get('from','')<=day<=r.get('to','')]
        if not current:
            messagebox.showinfo('Закрытие заявок','На выбранную дату нет открытых заявок.',parent=self); return
        if not messagebox.askyesno('Закрыть текущие заявки',f'Закрыть все {len(current)} заявок на дату {day}? Они исчезнут со схемы, но останутся в архиве.',parent=self): return
        try:
            stamp=datetime.now().isoformat(timespec='seconds')
            for r in current:
                r['closed_at']=stamp; r['closed_by_action']=True
                self.store.save(r)
            self.refresh()
            messagebox.showinfo('Готово',f'Закрыто заявок: {len(current)}',parent=self)
        except Exception as e: messagebox.showerror('Ошибка',str(e),parent=self)

    def restore_closed_requests(self):
        day=self.current()
        closed=[
            r for r in self.requests
            if r.get('closed_at')
            and r.get('closed_by_action')
            and r.get('from','')<=day<=r.get('to','')
        ]
        if not closed:
            messagebox.showinfo('Восстановление заявок',f'На дату {day} нет закрытых заявок для восстановления.',parent=self)
            return

        conflicts=[]
        closed_ids={r.get('id') for r in closed}
        for item in closed:
            try:
                spot=int(item.get('spot',0))
            except (TypeError,ValueError):
                continue
            for other in self.requests:
                if other.get('id') in closed_ids or other.get('closed_at'):
                    continue
                try:
                    same_spot=int(other.get('spot',0))==spot
                except (TypeError,ValueError):
                    same_spot=False
                if same_spot and other.get('from','')<=item.get('to','') and other.get('to','')>=item.get('from',''):
                    conflicts.append((item,other))
                    break

        message=f'Найдено закрытых заявок на дату {day}: {len(closed)}.\\n\\nВосстановить их?'
        if conflicts:
            message+=f'\\n\\nВнимание: у {len(conflicts)} заявок обнаружены пересечения с другими активными заявками. После восстановления они будут отмечены как конфликт.'
        if not messagebox.askyesno('Восстановить закрытые заявки',message,parent=self):
            return
        try:
            for item in closed:
                item.pop('closed_at',None)
                item.pop('closed_by_action',None)
                self.store.save(item)
            self.refresh()
            messagebox.showinfo('Восстановление заявок',f'Восстановлено заявок: {len(closed)}.',parent=self)
        except Exception as e:
            messagebox.showerror('Ошибка восстановления',str(e),parent=self)

    def details(self,n,rs):
        win=tk.Toplevel(self); win.title(f'Заявка · машиноместо № {n}'); win.geometry('560x500'); win.minsize(500,420); win.configure(bg='#f3f5f8')
        frm=ttk.Frame(win,padding=20); frm.pack(fill='both',expand=True)
        ttk.Label(frm,text=f'№ {n}',style='Title.TLabel').pack(anchor='w',pady=(0,14))
        for r in rs:
            arrived=self.arrived(r); box=ttk.LabelFrame(frm,text='Информация о заявке',padding=14); box.pack(fill='x',pady=6)
            person=str(r.get('person','')).strip()
            surname=person.split()[0] if person else 'Не указана'
            ttk.Label(box,text=f"Машиноместо: № {n}\nМарка автомобиля: {r.get('car','Не указана')}\nКомпания: {r.get('company','Не указана')}\nФамилия водителя: {surname}\nГосномер: {r.get('plate','')}\nПериод: {r.get('from','')} — {r.get('to','')}",justify='left').pack(anchor='w')
            row=ttk.Frame(box); row.pack(fill='x',pady=(12,0))
            ttk.Button(row,text='Отметить приезд' if not arrived else 'Отменить приезд',command=lambda x=r:self.arrival(x,win)).pack(side='left')
            ttk.Button(row,text='Изменить',command=lambda x=r:RequestDialog(self,x)).pack(side='left',padx=6)
            ttk.Button(row,text='Закрыть заявку',command=lambda x=r:self.close_request(x,win)).pack(side='left',padx=6)
            ttk.Button(row,text='Повторить заявку',command=lambda x=r:self.repeat_request(x,win)).pack(side='left')

    def close_request(self,r,win):
        if not messagebox.askyesno('Закрытие заявки','Закрыть заявку? Она исчезнет с текущей схемы, но останется в истории базы данных.',parent=win): return
        try:
            r['closed_at']=datetime.now().isoformat(timespec='seconds')
            r['closed_by_action']=True
            self.store.save(r); win.destroy(); self.refresh()
        except Exception as e: messagebox.showerror('Ошибка',str(e),parent=win)

    def repeat_request(self,r,win):
        copy=dict(r)
        copy.pop('id',None); copy.pop('closed_at',None); copy.pop('closed_by_action',None)
        copy['from']=date.today().isoformat(); copy['to']=date.today().isoformat()
        copy['arrivedDates']=[]; copy['arrivalTimes']={}
        win.destroy()
        RequestDialog(self,copy,spot=copy.get('spot'))

    def arrival(self,r,win):
        d=self.current(); dates=r.setdefault('arrivedDates',[]); times=r.setdefault('arrivalTimes',{})
        if d in dates: dates.remove(d); times.pop(d,None)
        else: dates.append(d); times[d]=datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        try: self.store.save(r); win.destroy(); self.refresh()
        except Exception as e: messagebox.showerror('Ошибка',str(e))
    def show_map(self):
        floor='-1' if self.floor.get()!='−2 этаж' else '-2'
        number = 1 if floor == '-1' else 2
        pdf_path = os.path.join(ASSET_DIR, f'{floor}.pdf')
        image_path = os.path.join(ASSET_DIR, f'floor-minus{number}-reference.webp')
        w=tk.Toplevel(self); w.title('Справочная схема · этаж '+floor); w.geometry('1200x850')
        try:
            from PIL import Image, ImageTk
            if os.path.exists(pdf_path):
                import fitz
                doc=fitz.open(pdf_path)
                page=doc.load_page(0)
                pix=page.get_pixmap(matrix=fitz.Matrix(1.5,1.5), alpha=False)
                im=Image.frombytes('RGB',(pix.width,pix.height),pix.samples)
                doc.close()
            else:
                im=Image.open(image_path).convert('RGB')
            im.thumbnail((1140,760))
            photo=ImageTk.PhotoImage(im)
            outer=ttk.Frame(w); outer.pack(fill='both',expand=True)
            lab=ttk.Label(outer,image=photo); lab.image=photo; lab.pack(expand=True)
        except Exception as e:
            ttk.Label(w,text=f'Не удалось открыть схему этажа {floor}: {e}').pack(padx=30,pady=30)

def local_ip():
    s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
    try: s.connect(('8.8.8.8',80)); ip=s.getsockname()[0]
    except Exception: ip='127.0.0.1'
    finally: s.close()
    return ip

def main():
    root=tk.Tk(); root.withdraw(); choice=messagebox.askyesnocancel('Запуск Parking Manager','Да — главный компьютер (сервер).\nНет — второй компьютер (клиент).\nОтмена — выход.')
    if choice is None: return
    if choice:
        cfg={}
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH,encoding='utf-8') as f: cfg=json.load(f)
            except Exception: cfg={}
        key=str(cfg.get('server_access_key','')).strip()
        if not key:
            key=secrets.token_urlsafe(24)
            cfg['server_access_key']=key
            try:
                os.makedirs(os.path.dirname(CONFIG_PATH),exist_ok=True)
                with open(CONFIG_PATH,'w',encoding='utf-8') as f: json.dump(cfg,f,ensure_ascii=False,indent=2)
            except Exception as e:
                messagebox.showerror('Ошибка сохранения кода доступа',f'Не удалось сохранить постоянный код доступа: {e}')
                return
        store=Store(DB_PATH); server=ApiServer(store,key)
        try: server.start()
        except Exception as e: messagebox.showerror('Ошибка запуска сервера',str(e)); return
        messagebox.showinfo('Главный компьютер запущен',f'Сервер запущен.\n\nАдрес: {local_ip()}\nПорт: {PORT}\nКод доступа: {key}\n\nКод не меняется при перезапуске программы.\nРазрешите доступ в брандмауэре Windows.')
        role='host'; info=f'{local_ip()}:{PORT}'
    else:
        cfg={}
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH,encoding='utf-8') as f: cfg=json.load(f)
            except Exception: pass
        host=simpledialog.askstring('Подключение','IP-адрес главного компьютера:',initialvalue=cfg.get('host',''))
        if not host: return
        key=simpledialog.askstring('Код доступа','Введите код доступа:',initialvalue=cfg.get('key',''))
        if not key: return
        try:
            store=RemoteStore(host.strip(),key.strip()); store.all()
            cfg.update(host=host.strip(),key=key.strip())
            with open(CONFIG_PATH,'w',encoding='utf-8') as f: json.dump(cfg,f,ensure_ascii=False,indent=2)
        except Exception as e: messagebox.showerror('Ошибка подключения',f'{e}\nПроверьте IP, код и брандмауэр.'); return
        role='client'; info=''
    root.destroy(); App(store,role,info).mainloop()
if __name__=='__main__': main()