"""Local desktop dashboard. No server, no automatic QRadar connection on startup."""
from pathlib import Path
from queue import Queue, Empty
from threading import Thread
import importlib.util
import math
import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import webbrowser

from . import __version__
from .config import ConfigError, load_config
from .gui_runner import execute_job, JobResult
from .history import History, read_history, comparable_records, series, change, metric_value, host_names


BG, SURFACE, INK, MUTED, BORDER = "#111720", "#19212c", "#edf2f7", "#a0adbd", "#2c3745"
NAV, NAV_ACTIVE, NAV_TEXT = "#151c26", "#253246", "#a5b2c2"
ACCENT, ACCENT_HOVER, CHART_SECONDARY = "#6c9ff5", "#3571d9", "#5bc3b4"
PRIMARY, PRIMARY_HOVER = "#356bc8", "#427be1"
GOOD, WARN, BAD, UNKNOWN = "#65c4a2", "#e4b56a", "#ed8892", "#a0adbd"
PALE, FIELD, HOVER = "#202a38", "#141c26", "#293647"
STATUS = {"complete": ("Tam veri", GOOD), "partial": ("Kısmi veri", WARN), "unavailable": ("Veri yok", BAD)}
LEVEL = {"Normal": GOOD, "Uyarı": WARN, "Kritik": BAD, "Bilinmiyor": UNKNOWN, "Devre dışı": MUTED, "Uygulanamaz": MUTED}
FONT = "Segoe UI" if os.name == "nt" else "DejaVu Sans"


def fmt(value, decimals=0):
    if type(value) not in (int, float) or (type(value) is float and not math.isfinite(value)):
        return "—"
    return f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def metric_fmt(value):
    return fmt(value, 2 if type(value) is float and value % 1 else 0)


def stamp(record):
    return record.generated_at.strftime("%d.%m.%Y  %H:%M:%S") if record else "Henüz rapor yok"


def health_summary(record):
    if not record:
        return {}
    value = record.model["metrics"].get("sources")
    return value if isinstance(value, dict) else {}


def label(parent, text="", *, size=11, bold=False, fg=INK, bg=None, **kwargs):
    return tk.Label(parent, text=text, font=(FONT, size, "bold" if bold else "normal"),
                    fg=fg, bg=bg or parent.cget("bg"), anchor="w", justify="left", **kwargs)


def button(parent, text, command, *, primary=False, **kwargs):
    normal = PRIMARY if primary else PALE
    active = PRIMARY_HOVER if primary else HOVER
    result = tk.Button(parent, text=text, command=command, font=(FONT, 10, "normal"),
                       bg=normal, fg="#ffffff" if primary else INK,
                       activebackground=active, activeforeground=INK, disabledforeground="#687585",
                       padx=12, pady=6, relief="flat", borderwidth=0, highlightthickness=1,
                       highlightbackground=PRIMARY if primary else BORDER, highlightcolor=ACCENT,
                       cursor="hand2", **kwargs)
    result.bind("<Enter>", lambda _: result.configure(bg=active) if result.cget("state") != "disabled" else None)
    result.bind("<Leave>", lambda _: result.configure(bg=normal))
    return result


def card(parent, **kwargs):
    return tk.Frame(parent, bg=SURFACE, highlightthickness=1, highlightbackground=BORDER, **kwargs)


def wrap_label(parent, text, *, fg=MUTED, size=10, bold=False, padding=26):
    result = label(parent, text, fg=fg, size=size, bold=bold, wraplength=680)
    parent.bind("<Configure>", lambda e: result.configure(wraplength=max(120, e.width-padding)), add="+")
    return result


def separator(parent, *, vertical=False):
    return tk.Frame(parent, bg=BORDER, width=1 if vertical else 1, height=1)


def dot(parent, color, size=8):
    item = tk.Canvas(parent, width=size, height=size, bg=parent.cget("bg"), highlightthickness=0)
    item.create_oval(0, 0, size-1, size-1, fill=color, outline="")
    return item


def line_icon(master, name, color, size=18):
    """Small monochrome UI glyphs rendered locally, no assets or dependencies."""
    paths = {
        "dashboard": [[(3,3),(8,3),(8,8),(3,8),(3,3)],[(11,3),(16,3),(16,8),(11,8),(11,3)],
                      [(3,11),(8,11),(8,16),(3,16),(3,11)],[(11,11),(16,11),(16,16),(11,16),(11,11)]],
        "run": [[(5,2),(11,2),(15,6),(15,16),(5,16),(5,2)],[(11,2),(11,6),(15,6)],
                [(8,10),(12,10)],[(10,8),(10,12)]],
        "history": [[(3,4),(16,4),(16,16),(3,16),(3,4)],[(3,8),(16,8)],[(6,11),(13,11)],[(6,14),(11,14)]],
        "trends": [[(3,3),(3,16),(16,16)],[(5,12),(8,8),(11,10),(16,4)]],
        "brand": [[(3,3),(16,3),(16,16),(3,16),(3,3)],[(4,10),(7,10),(9,5),(11,13),(13,9),(16,9)]],
    }
    img=tk.PhotoImage(master=master,width=size,height=size)
    for path in paths[name]:
        for (x0,y0),(x1,y1) in zip(path,path[1:]):
            x0,y0,x1,y1=[round(v*(size-1)/18) for v in (x0,y0,x1,y1)]
            n=max(abs(x1-x0),abs(y1-y0),1)
            for i in range(n+1):
                x,y=round(x0+(x1-x0)*i/n),round(y0+(y1-y0)*i/n)
                img.put(color,(x,y))
                if size>=26 and y+1<size:
                    img.put(color,(x,y+1))
    return img


class ScrollArea(tk.Frame):
    def __init__(self, parent):
        super().__init__(parent, bg=BG)
        self.canvas = tk.Canvas(self, bg=BG, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.inner = tk.Frame(self.canvas, bg=BG)
        self.item = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda _: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(self.item, width=e.width))


class TrendChart(tk.Canvas):
    """Time-scaled chart; gaps are left unconnected and zero is still plotted."""
    def __init__(self, parent, datasets, height=246):
        super().__init__(parent, height=height, bg=SURFACE, highlightthickness=0, borderwidth=0)
        self.datasets = datasets
        self._positions = []
        self.bind("<Configure>", lambda _: self.draw())
        self.bind("<Motion>", self.inspect)
        self.bind("<Leave>", lambda _:self.delete("inspect"))
        self.after_idle(self.draw)

    def draw(self):
        self.delete("all")
        self._positions = []
        w, h = self.winfo_width(), self.winfo_height()
        if w < 140 or h < 100:
            return
        points = [(t, v) for _, _, data in self.datasets for t, v in data]
        measured = [v for _, v in points if v is not None]
        if not measured:
            self.create_text(w/2, h/2-10, text="Karşılaştırılabilir ölçüm yok", font=(FONT, 12, "bold"), fill=INK)
            self.create_text(w/2, h/2+15, text="Tam veri içeren yeni raporlar geldikçe grafik oluşacak.", font=(FONT, 9), fill=MUTED)
            return
        dates = sorted({t.timestamp() for t, _ in points})
        start, end = dates[0], dates[-1]
        top = max(measured)
        if top == 0:
            top = 1
        else:
            step = 10 ** math.floor(math.log10(top))
            top = math.ceil(top/step)*step
        left, right, ytop, bottom = 53, w-18, 11, h-31
        usable_w, usable_h = right-left, bottom-ytop
        if usable_w <= 0 or usable_h <= 0:
            return
        def x(t):
            return left+usable_w/2 if start == end else left+(t.timestamp()-start)/(end-start)*usable_w
        def y(v):
            return bottom-(v/top)*usable_h
        for i in range(5):
            n = top*i/4
            yy = y(n)
            self.create_line(left, yy, right, yy, fill=BORDER, dash=(2,4) if i else ())
            self.create_text(left-8, yy, text=fmt(n, 2 if n % 1 else 0), anchor="e", fill=MUTED, font=(FONT, 9))
        for name, color, data in self.datasets:
            previous = None
            for t, v in data:
                if v is None:
                    previous = None
                    continue
                xx, yy = x(t), y(v)
                if previous is not None:
                    self.create_line(previous[0], previous[1], xx, yy, fill=color, width=2)
                self.create_oval(xx-2.5, yy-2.5, xx+2.5, yy+2.5, fill=color, outline=SURFACE, width=1)
                previous = (xx, yy)
        timestamps = {t.timestamp():t for t, _ in points}
        self._positions = [(x(timestamps[d]), timestamps[d]) for d in dates]
        self._bounds = (ytop,bottom)
        indices = sorted({round(i*(len(dates)-1)/3) for i in range(4)}) if len(dates)>1 else [0]
        # Label the time range, avoiding collisions for densely clustered samples.
        selected = []
        for i in indices:
            t = timestamps[dates[i]]
            xx = x(t)
            if not selected or xx-selected[-1][0] >= 77:
                selected.append((xx,t))
            elif i == len(dates)-1:
                selected[-1] = (xx,t)
        for xx,t in selected:
            anchor = "w" if xx <= left+4 else "e" if xx >= right-4 else "center"
            self.create_text(xx, bottom+15, text=t.strftime("%d.%m %H:%M"), anchor=anchor, fill=MUTED, font=(FONT, 9))

    def inspect(self,event):
        self.delete("inspect")
        if not self._positions:
            return
        xx, date=min(self._positions,key=lambda p:abs(p[0]-event.x))
        if abs(xx-event.x)>24:
            return
        ytop,bottom=self._bounds
        self.create_line(xx,ytop,xx,bottom,fill=MUTED,dash=(3,4),tags="inspect")
        lines=[date.strftime("%d.%m.%Y  %H:%M:%S")]
        for name,_,data in self.datasets:
            value=next((v for t,v in data if t==date),None)
            lines.append(f"{name}: {metric_fmt(value) if value is not None else 'Veri yok'}")
        x0=max(5,min(self.winfo_width()-198,xx+12))
        y0=max(5,min(self.winfo_height()-22-18*len(lines),event.y-12))
        txt=self.create_text(x0+9,y0+7,text="\n".join(lines),anchor="nw",fill=INK,font=(FONT,9),tags="inspect")
        x1,y1,x2,y2=self.bbox(txt)
        box=self.create_rectangle(x1-8,y1-5,x2+8,y2+6,fill=FIELD,outline=BORDER,tags="inspect")
        self.tag_lower(box,txt)


class HealthApp:
    def __init__(self, root, project=None, config_path=None):
        self.root = root
        self.project = Path(project or Path.cwd()).resolve()
        self.cfg_path = tk.StringVar(value=str(Path(config_path).resolve() if config_path else self.project/"config"/"lab.toml"))
        self.token = tk.StringVar()
        self.pdf = tk.BooleanVar(value=False)
        self.inventory = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value="Hazır • yerel raporlar")
        self.worker_status = tk.StringVar(value="Henüz yeni rapor işlemi başlatılmadı.")
        self.filter_mode = tk.StringVar(value="Canlı")
        self.trend_metric = tk.StringVar(value="EPS ortalamaları")
        self.trend_limit = tk.StringVar(value="Son 20 rapor")
        self.trend_host = tk.StringVar()
        self.cfg = None
        self.cfg_error = None
        self.live_history = History(())
        self.demo_history = History(())
        self.selected = None
        self.busy = False
        self.last_job_code = None
        self.jobs = Queue()
        self.page = "dashboard"
        self.scroll = None
        self.nav = {}
        self.nav_markers = {}
        self.nav_images = {}
        self.root.title("QRadar Health Check")
        self.root.geometry("1360x850")
        self.root.minsize(1080, 700)
        self.root.configure(bg=BG)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.app_icon=line_icon(root,"brand",ACCENT,32)
        self.root.iconphoto(True,self.app_icon)
        self._style()
        self._shell()
        self.refresh(select_latest=True)
        self.show("dashboard")
        self.root.bind_all("<MouseWheel>", self._wheel, add="+")
        if os.name=="nt":
            self.root.after(100,self._dark_title)

    def _dark_title(self):
        try:
            import ctypes
            from ctypes import wintypes
            ancestor=ctypes.windll.user32.GetAncestor
            ancestor.argtypes=[wintypes.HWND,wintypes.UINT]
            ancestor.restype=wintypes.HWND
            hwnd=ancestor(self.root.winfo_id(),2)
            value=ctypes.c_int(1)
            for attribute in (20,19):
                if ctypes.windll.dwmapi.DwmSetWindowAttribute(wintypes.HWND(hwnd),attribute,ctypes.byref(value),ctypes.sizeof(value))==0:
                    break
        except (OSError,AttributeError,TypeError,tk.TclError):
            pass

    def _style(self):
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=INK,
                        rowheight=34, font=(FONT, 10), borderwidth=0, relief="flat",
                        bordercolor=BORDER, lightcolor=BORDER,darkcolor=BORDER,focuscolor=BORDER)
        style.configure("Treeview.Heading", background=FIELD, foreground=MUTED, font=(FONT, 10, "bold"),
                        relief="flat", borderwidth=0, padding=8)
        style.map("Treeview.Heading", background=[("active", PALE)])
        style.map("Treeview", background=[("selected", NAV_ACTIVE)], foreground=[("selected", INK)])
        style.configure("TCombobox", fieldbackground=FIELD, background=PALE, foreground=INK,
                        bordercolor=BORDER, lightcolor=BORDER,darkcolor=BORDER, arrowcolor=MUTED, padding=6, font=(FONT,10))
        style.map("TCombobox", fieldbackground=[("readonly", FIELD)],foreground=[("readonly", INK),("disabled",MUTED)],
                  selectbackground=[("readonly",FIELD)],selectforeground=[("readonly",INK)])
        style.configure("TEntry", fieldbackground=FIELD, foreground=INK, insertcolor=INK,
                        bordercolor=BORDER, lightcolor=BORDER,darkcolor=BORDER, padding=6)
        style.map("TEntry", fieldbackground=[("readonly",FIELD),("disabled",PALE)],foreground=[("readonly",MUTED),("disabled",MUTED)])
        style.configure("Vertical.TScrollbar", background=BORDER, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED,
                        lightcolor=BORDER,darkcolor=BORDER, relief="flat", arrowsize=11)
        style.map("Vertical.TScrollbar",background=[("disabled",PALE),("active",HOVER)],
                  troughcolor=[("disabled",BG)],arrowcolor=[("disabled",MUTED)],
                  lightcolor=[("disabled",BORDER)],darkcolor=[("disabled",BORDER)],bordercolor=[("disabled",BG)])
        self.root.option_add("*TCombobox*Listbox.background",FIELD)
        self.root.option_add("*TCombobox*Listbox.foreground",INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground",NAV_ACTIVE)
        self.root.option_add("*TCombobox*Listbox.selectForeground",INK)

    def _shell(self):
        sidebar = tk.Frame(self.root, bg=NAV, width=202)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)
        brand = tk.Frame(sidebar, bg=NAV)
        brand.pack(fill="x", padx=17, pady=(21, 23))
        icon=label(brand,image=self.app_icon,size=12);icon.pack(side="left",padx=(0,10))
        wordmark=tk.Frame(brand,bg=NAV);wordmark.pack(side="left")
        label(wordmark, "QRadar", size=15, bold=True).pack(anchor="w")
        label(wordmark, "Health Check", size=9, fg=MUTED).pack(anchor="w")
        separator(sidebar).pack(fill="x",padx=12,pady=(0,14))
        label(sidebar,"ÇALIŞMA ALANI",size=8,bold=True,fg=MUTED).pack(anchor="w",padx=20,pady=(0,8))
        for key, text in (("dashboard", "Genel Bakış"), ("run", "Rapor Oluştur"), ("history", "Rapor Geçmişi"), ("trends", "Trend Analizi")):
            row=tk.Frame(sidebar,bg=NAV)
            row.pack(fill="x",padx=9,pady=2)
            marker=tk.Frame(row,bg=NAV,width=3);marker.pack(side="left",fill="y")
            self.nav_markers[key]=marker
            self.nav_images[key]=(line_icon(self.root,key,NAV_TEXT),line_icon(self.root,key,ACCENT))
            item = tk.Button(row, text="   "+text, anchor="w", command=lambda p=key:self.show(p),
                             image=self.nav_images[key][0],compound="left",
                             bg=NAV, fg=NAV_TEXT, activebackground=NAV_ACTIVE, activeforeground=INK,
                             font=(FONT, 10), padx=12, pady=11, relief="flat", borderwidth=0, cursor="hand2")
            item.pack(side="left",fill="x",expand=True)
            item.bind("<Enter>",lambda e,p=key:e.widget.configure(bg=NAV_ACTIVE if p==self.page else PALE))
            item.bind("<Leave>",lambda e,p=key:e.widget.configure(bg=NAV_ACTIVE if p==self.page else NAV))
            self.nav[key] = item
        bottom = tk.Frame(sidebar, bg=NAV)
        bottom.pack(side="bottom", fill="x", padx=16, pady=15)
        separator(bottom).pack(fill="x",pady=(0,12))
        mode=tk.Frame(bottom,bg=NAV);mode.pack(fill="x")
        dot(mode,GOOD,7).pack(side="left",padx=(0,7))
        label(mode, "Salt okunur", fg=MUTED, size=9).pack(side="left")
        label(bottom, f"Yerel uygulama   ·   {__version__}", fg=MUTED, size=8).pack(anchor="w", pady=(6,0))
        self.content = tk.Frame(self.root, bg=BG)
        self.content.pack(side="left", fill="both", expand=True)
        header = tk.Frame(self.content, bg=NAV, height=57, highlightthickness=0)
        header.pack(fill="x")
        header.pack_propagate(False)
        titles = tk.Frame(header, bg=NAV)
        titles.pack(side="left", fill="both", expand=True, padx=20, pady=12)
        self.title = label(titles, "", bold=True, size=14)
        self.title.pack(side="left")
        self.subtitle = label(titles, "", size=9, fg=MUTED)
        button(header, "+  Yeni rapor", lambda:self.show("run"), primary=True).pack(side="right", padx=(8,20), pady=9)
        button(header, "Yenile", self.refresh_view).pack(side="right",pady=9)
        separator(self.content).pack(fill="x")
        footer = tk.Frame(self.content, bg=NAV, highlightthickness=0)
        footer.pack(side="bottom", fill="x")
        label(footer, textvariable=self.status, fg=MUTED, size=9).pack(side="left", padx=20, pady=5)
        self.footer_count=label(footer,"",fg=MUTED,size=9);self.footer_count.pack(side="right",padx=20,pady=5)
        self.body = tk.Frame(self.content, bg=BG)
        self.body.pack(fill="both", expand=True)

    def refresh(self, select_latest=False, mode=None):
        prior = self.selected.folder if self.selected else None
        self.cfg = None
        self.cfg_error = None
        try:
            self.cfg = load_config(Path(self.cfg_path.get()), check_local=False)
        except ConfigError as exc:
            self.cfg_error = str(exc)
        if self.cfg:
            self.live_history = read_history(self.cfg.output_dir, "live")
        elif Path(self.cfg_path.get()) == self.project/"config"/"lab.toml" and not Path(self.cfg_path.get()).exists():
            self.live_history = read_history(self.project/"reports"/"live", "live")
        else:
            self.live_history = History((), 1)
        self.demo_history = read_history(self.project/"reports"/"demo", "demo")
        all_records = self.live_history.records + self.demo_history.records
        if select_latest:
            candidates = (self.demo_history.records if mode == "demo" else
                          self.live_history.records if mode == "live" else
                          self.live_history.records or self.demo_history.records)
            self.selected = candidates[0] if candidates else None
        else:
            self.selected = next((r for r in all_records if r.folder == prior), None) or (all_records[0] if all_records else None)

    def refresh_view(self):
        if self.busy:
            return
        self.refresh()
        self.show(self.page, clear_token=False)

    def _wheel(self, event):
        if self.scroll is None:
            return
        widget = event.widget
        while widget is not None:
            if widget == self.scroll:
                self.scroll.canvas.yview_scroll(-int(event.delta/120), "units")
                return "break"
            widget = getattr(widget, "master", None)

    def show(self, page, clear_token=True):
        if clear_token and self.page == "run" and page != "run":
            self.token.set("")
        self.page = page
        for k,b in self.nav.items():
            b.configure(bg=NAV_ACTIVE if k==page else NAV, fg=INK if k==page else NAV_TEXT,
                        image=self.nav_images[k][1 if k==page else 0])
            self.nav_markers[k].configure(bg=ACCENT if k==page else NAV)
        for child in self.body.winfo_children():
            child.destroy()
        self.scroll = None
        titles = {"dashboard": ("Genel bakış", "Son rapor, sağlık durumu ve öncelikli kontroller"),
                  "run": ("Rapor oluştur", "Yetkili QRadar verisi veya çevrimdışı demo"),
                  "history": ("Rapor geçmişi", "Yerel olarak kaydedilmiş HTML, JSON ve PDF raporları"),
                  "trends": ("Trend analizi", "Aynı ortamdaki karşılaştırılabilir ölçümler")}
        self.title.configure(text=titles[page][0]); self.subtitle.configure(text=titles[page][1])
        self.footer_count.configure(text=f"{len(self.live_history.records)} canlı · {len(self.demo_history.records)} demo")
        if page == "history":
            self.history_page(self.body)
        else:
            self.scroll = ScrollArea(self.body)
            self.scroll.pack(fill="both", expand=True)
            panel = tk.Frame(self.scroll.inner, bg=BG)
            panel.pack(fill="both", expand=True, padx=20, pady=15)
            {"dashboard":self.dashboard, "run":self.run_page, "trends":self.trends_page}[page](panel)

    def _status_badge(self, parent, text, color):
        item=tk.Frame(parent,bg=parent.cget("bg"))
        dot(item,color,7).pack(side="left",padx=(0,6))
        label(item,text,size=9,bold=False,fg=color).pack(side="left")
        return item

    def _section_title(self, parent, title, sub=None):
        label(parent, title, size=12, bold=True).pack(anchor="w", padx=14, pady=(11, 4))
        if sub:
            wrap_label(parent, sub, size=9).pack(fill="x", padx=14, pady=(0, 7))

    def _metric_card(self, parent, title, value, detail, color=INK):
        box = card(parent)
        label(box, title, size=9, fg=MUTED).pack(anchor="w", padx=14, pady=(11,0))
        label(box, value, size=23, bold=True, fg=color).pack(anchor="w", padx=14, pady=(3,0))
        wrap_label(box, detail, size=9).pack(fill="x", padx=14, pady=(3,10))
        return box

    def _report_actions(self, parent, record):
        button(parent, "HTML aç", lambda:self.open_file(record, "html"), state="normal" if record and self._exists(record.html) else "disabled").pack(side="left", padx=(0,8))
        button(parent, "PDF aç", lambda:self.open_file(record, "pdf"), state="normal" if record and record.has_pdf else "disabled").pack(side="left")

    @staticmethod
    def _exists(path):
        try:
            return path.is_file() and not path.is_symlink()
        except OSError:
            return False

    def open_file(self, record, kind):
        if not record:
            return
        path = record.pdf if kind == "pdf" else record.html
        if not self._exists(path) or (kind == "pdf" and not record.has_pdf):
            messagebox.showinfo("Rapor bulunamadı", "Bu rapor için dosya mevcut veya okunabilir değil.", parent=self.root)
            return
        try:
            if os.name == "nt":
                os.startfile(str(path))
            else:
                webbrowser.open(path.as_uri())
        except OSError:
            messagebox.showerror("Rapor açılamadı", "Varsayılan dosya görüntüleyicisini kontrol edin.", parent=self.root)

    def _comparable(self, limit=20):
        r = self.selected
        hist = self.demo_history.records if r and r.mode == "demo" else self.live_history.records
        return comparable_records(hist, r, limit)

    def dashboard(self, panel):
        rec = self.selected
        if rec is None:
            empty = card(panel)
            empty.pack(fill="x")
            self._section_title(empty, "Henüz rapor yok", "İlk çevrimdışı demo veya yetkili canlı raporu oluşturarak başlayın.")
            button(empty, "Rapor oluştur", lambda:self.show("run"), primary=True).pack(anchor="w", padx=15, pady=(5,18))
            return
        summary, metrics, scope = health_summary(rec), rec.model["metrics"], rec.model["scope"]
        # Only the environment identity and relevant report actions occupy the header.
        overview = tk.Frame(panel,bg=BG); overview.pack(fill="x",pady=(0,12))
        left=tk.Frame(overview,bg=BG);left.pack(side="left",fill="both",expand=True)
        label(left,rec.instance,size=21,bold=True).pack(anchor="w")
        label(left,("Demo / sentetik veri" if rec.mode=="demo" else "Canlı rapor / QRadar REST")+"   ·   "+stamp(rec),
              fg=MUTED,size=9).pack(anchor="w",pady=(3,0))
        right=tk.Frame(overview,bg=BG);right.pack(side="right",pady=2)
        self._report_actions(right,rec)
        text,color=STATUS.get(rec.coverage,("Bilinmiyor",UNKNOWN))
        level=scope.get("health","Bilinmiyor")
        health_color=LEVEL.get(level,UNKNOWN)
        status_line=card(panel);status_line.pack(fill="x",pady=(0,10))
        tk.Frame(status_line,bg=health_color,width=3).pack(side="left",fill="y")
        flags=tk.Frame(status_line,bg=SURFACE);flags.pack(side="left",fill="x",expand=True,padx=12,pady=7)
        self._status_badge(flags,"Sistem sağlığı: "+str(level),health_color).pack(side="left")
        separator(flags,vertical=True).pack(side="left",fill="y",padx=13)
        self._status_badge(flags,"Veri kapsamı: "+text,color).pack(side="left")
        error_count=len(rec.model.get("errors",[])) if isinstance(rec.model.get("errors"),list) else 0
        if error_count:
            label(status_line,f"{error_count} eksik kontrol",fg=WARN,size=9).pack(side="right",padx=13,pady=7)
        # A single compact telemetry band rather than a collection of floating cards.
        kpis=card(panel);kpis.pack(fill="x")
        data=[
            ("Log kaynakları",fmt(summary.get("total")),f'{fmt(summary.get("enabled"))} etkin',INK),
            ("Kritik kaynak",fmt(summary.get("critical")),"Kaynak sağlığı",BAD if type(summary.get("critical")) in (int,float) and summary["critical"]>0 else INK),
            ("1 saat ort. EPS",metric_fmt(metrics.get("eps_1h")),f'{fmt(metrics.get("events_1h"))} olay',INK),
            ("24 saat ort. EPS",metric_fmt(metrics.get("eps_24h")),f'{fmt(metrics.get("events_24h"))} olay',INK),
            ("Açık offense",fmt(metrics.get("open_offenses")),"Görünür kayıtlar",INK),
        ]
        for i,(title,value,detail,c) in enumerate(data):
            kpis.columnconfigure(i,weight=1,uniform="telemetry")
            cell=tk.Frame(kpis,bg=SURFACE)
            cell.grid(row=0,column=i,sticky="nsew")
            if i:
                separator(cell,vertical=True).pack(side="left",fill="y",pady=12)
            body=tk.Frame(cell,bg=SURFACE);body.pack(side="left",fill="both",expand=True,padx=12,pady=10)
            label(body,title,size=9,fg=MUTED).pack(anchor="w")
            label(body,value,size=23,bold=True,fg=c).pack(anchor="w",pady=(2,1))
            label(body,detail,size=9,fg=MUTED).pack(anchor="w")
        split = tk.Frame(panel,bg=BG); split.pack(fill="x",pady=10)
        split.columnconfigure(0,weight=7,uniform="trend"); split.columnconfigure(1,weight=5,uniform="trend")
        trend = card(split); trend.grid(row=0,column=0,sticky="nsew",padx=(0,5))
        trend_head=tk.Frame(trend,bg=SURFACE);trend_head.pack(fill="x",padx=13,pady=(10,4))
        label(trend_head,"Olay işleme hızı",bold=True,size=12).pack(side="left")
        button(trend_head,"Trendler",lambda:self.show("trends")).pack(side="right")
        samples=self._comparable(20)
        datasets=[("1 saat ort. EPS",ACCENT,series(samples,"eps_1h")),("24 saat ort. EPS",CHART_SECONDARY,series(samples,"eps_24h"))]
        self._legend(trend,datasets)
        TrendChart(trend,datasets,height=170).pack(fill="x",padx=8,pady=(0,3))
        label(trend,f"{len(samples)} rapor  ·  Eksik ölçüm = boşluk",size=9,fg=MUTED).pack(anchor="w",padx=13,pady=(0,9))
        states = card(split); states.grid(row=0,column=1,sticky="nsew",padx=(5,0))
        self._section_title(states,"Log kaynağı sağlığı")
        self._source_distribution(states,summary)
        lower=tk.Frame(panel,bg=BG);lower.pack(fill="x",pady=(0,5))
        lower.columnconfigure(0,weight=7,uniform="lower")
        lower.columnconfigure(1,weight=5,uniform="lower")
        sys_area=tk.Frame(lower,bg=BG);sys_area.grid(row=0,column=0,sticky="nsew",padx=(0,5))
        self._system_summary(sys_area,rec)
        actions=card(lower);actions.grid(row=0,column=1,sticky="nsew",padx=(5,0))
        self._section_title(actions,"Öncelikli bulgular")
        findings=rec.model.get("findings",[])
        if isinstance(findings,list) and findings:
            for item in findings[:3]:
                if not isinstance(item,dict):continue
                separator(actions).pack(fill="x",padx=13,pady=(5,0))
                box=tk.Frame(actions,bg=SURFACE);box.pack(fill="x",padx=13,pady=(6,4))
                issue_level=str(item.get("level","Bilinmiyor"))
                self._status_badge(box,issue_level,LEVEL.get(issue_level,UNKNOWN)).pack(anchor="w")
                wrap_label(box,str(item.get("name","Kontrol")),size=10,bold=True,fg=INK,padding=5).pack(fill="x",pady=(4,3))
                wrap_label(box,str(item.get("action","")),size=9,padding=5).pack(fill="x")
        else:
            wrap_label(actions,"Öncelikli bulgu yok; veri kapsamını kontrol edin.").pack(fill="x",padx=13,pady=11)
        tk.Frame(actions,bg=SURFACE,height=8).pack()

    def _source_distribution(self, parent, summary):
        items=[("normal","Normal",GOOD),("warning","Uyarı",WARN),("critical","Kritik",BAD),
               ("unknown","Bilinmiyor","#7f92ab"),("disabled","Devre dışı","#4c596c")]
        total=summary.get("total")
        valid=type(total) is int and total>0 and all(type(summary.get(k)) is int and summary[k]>=0 for k,_,_ in items) and sum(summary[k] for k,_,_ in items)==total
        bar=tk.Canvas(parent,height=12,bg=SURFACE,highlightthickness=0)
        bar.pack(fill="x",padx=14,pady=(8,9))
        def draw(event):
            bar.delete("all")
            bar.create_rectangle(0,0,event.width,12,fill=PALE,outline="")
            if valid:
                start=0
                for key,_,color in items:
                    end=start+event.width*summary[key]/total
                    if end>start:
                        bar.create_rectangle(start,0,end,12,fill=color,outline="")
                    start=end
        bar.bind("<Configure>",draw)
        for key,title,color in items:
            number=summary.get(key)
            row=tk.Frame(parent,bg=SURFACE)
            row.pack(fill="x",padx=14,pady=3)
            dot(row,color,7).pack(side="left",padx=(0,9))
            label(row,title,size=10).pack(side="left")
            p="%" + fmt(number*100/total,1) if valid else "—"
            label(row,p,size=9,fg=MUTED,width=8).pack(side="right")
            label(row,fmt(number),size=10,bold=True,width=5).pack(side="right")
        label(parent,f'Toplam {fmt(total)} kaynak',size=9,fg=MUTED).pack(anchor="w",padx=14,pady=(7,10))

    def _system_summary(self, panel, record):
        metrics=record.model["metrics"]
        system=card(panel); system.pack(fill="both",expand=True); self._section_title(system,"Altyapı kontrolleri")
        rows=[]
        for r in metrics.get("host_health") or []:
            if isinstance(r,dict):rows.append((f'{r.get("label","Metrik")} ort. · {r.get("name","Host")}', fmt(r.get("avg_percent"),1)+" %" if r.get("avg_percent") is not None else "—",r.get("decision","Bilinmiyor")))
        for r in metrics.get("disk_health") or []:
            if isinstance(r,dict):rows.append((f'{r.get("partition","Disk")} maks. · {r.get("name","Host")}', fmt(r.get("max_percent"),1)+" %" if r.get("max_percent") is not None else "—",r.get("decision","Bilinmiyor")))
        for r in metrics.get("ha_health") or []:
            if isinstance(r,dict):rows.append(("HA · "+str(r.get("name","Host")),str(r.get("topology","—")).replace("HA yapılandırılmamış","Yapılandırılmamış"),r.get("decision","Bilinmiyor")))
        pool=metrics.get("license_pool")
        if isinstance(pool,dict):
            for r in pool.get("pools",[]):
                if isinstance(r,dict):rows.append((str(r.get("name","Lisans"))+" lisansı",fmt(r.get("allocated"))+" / "+fmt(r.get("total")),r.get("decision","Bilinmiyor")))
        if rows:
            table=tk.Frame(system,bg=SURFACE);table.pack(fill="x",padx=12,pady=(4,6))
            table.columnconfigure(0,weight=5,uniform="infra")
            table.columnconfigure(1,weight=4,uniform="infra")
            table.columnconfigure(2,weight=3,uniform="infra")
            for i,heading in enumerate(("Kontrol","Ölçüm","Durum")):
                label(table,heading,size=9,fg=MUTED,bg=FIELD,bold=True,padx=8,pady=7).grid(row=0,column=i,sticky="nsew")
            for idx,(name,value,decision) in enumerate(rows,1):
                row=idx*2
                bg=SURFACE if idx%2 else PALE
                label(table,name,size=9,bg=bg,padx=8,pady=6).grid(row=row,column=0,sticky="nsew")
                label(table,value,size=9,bold=True,bg=bg,padx=8,pady=6).grid(row=row,column=1,sticky="nsew")
                label(table,str(decision),size=9,fg=LEVEL.get(str(decision),UNKNOWN),bg=bg,padx=8,pady=6).grid(row=row,column=2,sticky="nsew")
                separator(table).grid(row=row+1,column=0,columnspan=3,sticky="ew")
        else:wrap_label(system,"Bu raporda sistem verisi bulunmuyor veya istenmedi.").pack(fill="x",padx=13,pady=8)
        errors=record.model.get("errors",[])
        if isinstance(errors,list) and errors:
            separator(system).pack(fill="x",padx=12,pady=(4,4))
            for err in errors[:15]:
                if isinstance(err,dict):wrap_label(system,f'{err.get("section","Kontrol")} · {err.get("reason","")}',fg=WARN,size=9).pack(fill="x",padx=13,pady=4)
        tk.Frame(system,bg=SURFACE,height=9).pack()

    def _legend(self,parent,datasets):
        row=tk.Frame(parent,bg=SURFACE);row.pack(anchor="w",padx=15,pady=(0,4))
        for name,color,_ in datasets:
            tk.Frame(row,bg=color,width=13,height=4).pack(side="left",padx=(0,5))
            label(row,name,size=9,fg=MUTED).pack(side="left",padx=(0,13))

    def trends_page(self,panel):
        rec=self.selected
        control=card(panel);control.pack(fill="x",pady=(0,10))
        self._section_title(control,"Karşılaştırma",f'{rec.instance} • {"Canlı" if rec.mode=="live" else "Demo"} • {stamp(rec)}' if rec else "Önce bir rapor seçin.")
        row=tk.Frame(control,bg=SURFACE);row.pack(fill="x",padx=15,pady=(6,15))
        label(row,"Metrik",size=10,bold=True).pack(side="left",padx=(0,8))
        choice=ttk.Combobox(row,textvariable=self.trend_metric,values=("EPS ortalamaları","Açık offense","Kaynak sağlığı","CPU ve RAM","Disk doluluğu"),state="readonly",width=22);choice.pack(side="left")
        label(row,"Aralık",size=10,bold=True).pack(side="left",padx=(24,8))
        limit=ttk.Combobox(row,textvariable=self.trend_limit,values=("Son 10 rapor","Son 20 rapor","Son 50 rapor"),state="readonly",width=17);limit.pack(side="left")
        choice.bind("<<ComboboxSelected>>",lambda _:self.show("trends",clear_token=False));limit.bind("<<ComboboxSelected>>",lambda _:self.show("trends",clear_token=False))
        button(row,"Rapor seç",lambda:self.show("history")).pack(side="right")
        limit_n={"Son 10 rapor":10,"Son 20 rapor":20,"Son 50 rapor":50}.get(self.trend_limit.get(),20)
        records=self._comparable(limit_n)
        options={"EPS ortalamaları":[("1 saat ort. EPS",ACCENT,"eps_1h"),("24 saat ort. EPS",CHART_SECONDARY,"eps_24h")],
                 "Açık offense":[("Açık offense",ACCENT,"open_offenses")],
                 "Kaynak sağlığı":[("Kritik kaynak",BAD,"critical_sources"),("Uyarı kaynak",WARN,"warning_sources")],
                 "CPU ve RAM":[("CPU ort. %",ACCENT,"cpu_avg"),("RAM ort. %",CHART_SECONDARY,"ram_avg")],
                 "Disk doluluğu":[("/store maks. %",BAD,"store_max"),("/opt maks. %",ACCENT,"opt_max")]}
        selected=options.get(self.trend_metric.get(),options["EPS ortalamaları"])
        host = None
        if self.trend_metric.get() in ("CPU ve RAM","Disk doluluğu"):
            names = host_names(records)
            if self.trend_host.get() not in names:
                self.trend_host.set(names[0] if names else "")
            host = self.trend_host.get()
            host_row=tk.Frame(control,bg=SURFACE);host_row.pack(fill="x",padx=15,pady=(0,15))
            label(host_row,"Host",size=10,bold=True).pack(side="left",padx=(0,8))
            hosts=ttk.Combobox(host_row,textvariable=self.trend_host,values=names,state="readonly" if names else "disabled",width=30);hosts.pack(side="left")
            hosts.bind("<<ComboboxSelected>>",lambda _:self.show("trends",clear_token=False))
        datasets=[(label_,color,series(records,key,host=host)) for label_,color,key in selected]
        cards=tk.Frame(panel,bg=BG);cards.pack(fill="x",pady=(0,10))
        for i,(title,color,data) in enumerate(datasets):
            delta=change(data); latest=data[-1][1] if data else None; valid=sum(v is not None for _,v in data)
            detail=f"{valid}/{len(data)} geçerli ölçüm • Önceki rapora göre " + (("+" if delta>0 else "")+metric_fmt(delta) if delta is not None else "karşılaştırılamıyor")
            cards.columnconfigure(i,weight=1,uniform="trendcards");self._metric_card(cards,title,metric_fmt(latest),detail,color).grid(row=0,column=i,sticky="nsew",padx=(0,8 if i<len(datasets)-1 else 0))
        chart=card(panel);chart.pack(fill="x",pady=(0,10));self._section_title(chart,"Zaman serisi", "Gerçek rapor zamanları · Eksik ölçümler boş bırakılır")
        self._legend(chart,datasets);TrendChart(chart,datasets,height=245).pack(fill="x",padx=12,pady=(0,8))
        wrap_label(chart,"Yalnız aynı çıktı ortamı ve aynı rapor modu karşılaştırılır. Token yetki kapsamı veya kaynak yapılandırması değiştiyse sonuçların karşılaştırılabilirliğini ayrıca doğrulayın.",size=9).pack(fill="x",padx=15,pady=(0,15))
        data=card(panel);data.pack(fill="x");self._section_title(data,"Ölçüm kayıtları")
        self._trend_table(data,records,selected,host=host)

    def _trend_table(self,parent,records,selected,host=None):
        columns=["date","coverage"]+[k for _,_,k in selected]
        table_row=tk.Frame(parent,bg=SURFACE);table_row.pack(fill="x",padx=15,pady=(4,15))
        tree=ttk.Treeview(table_row,columns=columns,show="headings",height=min(8,max(2,len(records))))
        for key,title in [("date","Rapor zamanı"),("coverage","Kapsam")]+[(k,n) for n,_,k in selected]:
            tree.heading(key,text=title);tree.column(key,width=180,anchor="w")
        tree.tag_configure("even",background=SURFACE)
        tree.tag_configure("odd",background=PALE)
        for i,r in enumerate(reversed(records)):tree.insert("","end",tags=("odd" if i%2 else "even",),values=[stamp(r),STATUS.get(r.coverage,("Bilinmiyor",UNKNOWN))[0]]+[metric_fmt(metric_value(r,key,host=host)) for _,_,key in selected])
        scroll=ttk.Scrollbar(table_row,orient="vertical",command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        tree.pack(side="left",fill="x",expand=True)

    def history_page(self,parent):
        panel=tk.Frame(parent,bg=BG);panel.pack(fill="both",expand=True,padx=20,pady=15)
        toolbar=card(panel);toolbar.pack(fill="x",pady=(0,12));row=tk.Frame(toolbar,bg=SURFACE);row.pack(fill="x",padx=15,pady=13)
        label(row,"Rapor türü",bold=True,size=10).pack(side="left",padx=(0,8))
        filter_=ttk.Combobox(row,textvariable=self.filter_mode,values=("Canlı","Demo","Tümü"),state="readonly",width=12);filter_.pack(side="left")
        filter_.bind("<<ComboboxSelected>>",lambda _:self.show("history"));label(row,f'{len(self.live_history.records)} canlı • {len(self.demo_history.records)} demo',fg=MUTED,size=10).pack(side="left",padx=18)
        if self.live_history.skipped+ self.demo_history.skipped:label(row,f'{self.live_history.skipped+self.demo_history.skipped} okunamayan rapor',fg=WARN,size=9).pack(side="right")
        container=card(panel);container.pack(fill="both",expand=True)
        tree_frame=tk.Frame(container,bg=SURFACE);tree_frame.pack(fill="both",expand=True,padx=8,pady=8)
        columns=("time","mode","instance","coverage","sources","eps","offenses","pdf")
        tree=ttk.Treeview(tree_frame,columns=columns,show="headings",selectmode="browse")
        titles=[("time","Rapor zamanı",173),("mode","Tür",66),("instance","Ortam",145),("coverage","Kapsam",100),("sources","Kaynak",76),("eps","24s EPS",90),("offenses","Offense",85),("pdf","PDF",58)]
        for key,title,w in titles:tree.heading(key,text=title);tree.column(key,width=w,minwidth=54,stretch=key in ("instance","time"),anchor="w")
        scroll=ttk.Scrollbar(tree_frame,orient="vertical",command=tree.yview);tree.configure(yscrollcommand=scroll.set);scroll.pack(side="right",fill="y");tree.pack(side="left",fill="both",expand=True)
        tree.tag_configure("even",background=SURFACE)
        tree.tag_configure("odd",background=PALE)
        mode=self.filter_mode.get();records=self.live_history.records if mode=="Canlı" else self.demo_history.records if mode=="Demo" else tuple(sorted(self.live_history.records+self.demo_history.records,key=lambda r:r.generated_at,reverse=True))
        mapping={}
        for i,r in enumerate(records):
            ident=str(i);mapping[ident]=r;tree.insert("","end",iid=ident,tags=("odd" if i%2 else "even",),values=(stamp(r),"Canlı" if r.mode=="live" else "Demo",r.instance,STATUS[r.coverage][0],fmt(metric_value(r,"total_sources",complete_only=False)),metric_fmt(metric_value(r,"eps_24h",complete_only=False)),fmt(metric_value(r,"open_offenses",complete_only=False)),"Var" if r.has_pdf else "—"))
        def selected():return mapping.get(tree.selection()[0]) if tree.selection() else None
        def dashboard():
            rec=selected()
            if rec:self.selected=rec;self.show("dashboard")
        def trends():
            rec=selected()
            if rec:self.selected=rec;self.show("trends")
        controls=tk.Frame(container,bg=SURFACE);controls.pack(fill="x",padx=14,pady=(0,14))
        details=label(controls,"Bir rapor seçin",fg=MUTED,size=10);details.pack(side="left",fill="x",expand=True)
        actions=[button(controls,"HTML aç",lambda:self.open_file(selected(),"html")),button(controls,"PDF aç",lambda:self.open_file(selected(),"pdf")),button(controls,"Trendleri gör",trends),button(controls,"Özete yükle",dashboard,primary=True)]
        for b in actions:b.pack(side="left",padx=(7,0))
        def selection(_=None):
            r=selected();details.configure(text=stamp(r) if r else "Bir rapor seçin")
            for b,enabled in zip(actions,[r and self._exists(r.html),r and r.has_pdf,r,r]):b.configure(state="normal" if enabled else "disabled")
        tree.bind("<<TreeviewSelect>>",selection);tree.bind("<Double-1>",lambda _:dashboard())
        if records:
            wanted=next((k for k,r in mapping.items() if self.selected and r.folder==self.selected.folder),"0");tree.selection_set(wanted);tree.see(wanted)
        selection()

    def run_page(self,panel):
        split=tk.Frame(panel,bg=BG);split.pack(fill="x")
        split.columnconfigure(0,weight=7,uniform="create")
        split.columnconfigure(1,weight=4,uniform="create")
        form=card(split);form.grid(row=0,column=0,sticky="nsew",padx=(0,6))
        self._section_title(form,"Canlı QRadar raporu","Bağlantı yalnız rapor oluşturma düğmesine basıldığında başlar.")
        separator(form).pack(fill="x",padx=14,pady=(3,4))
        config_row=tk.Frame(form,bg=SURFACE);config_row.pack(fill="x",padx=15,pady=(6,2))
        label(config_row,"Ayar dosyası",size=10,bold=True).pack(anchor="w",pady=(0,5))
        field=tk.Frame(config_row,bg=SURFACE);field.pack(fill="x")
        entry=ttk.Entry(field,textvariable=self.cfg_path,state="readonly",font=(FONT,10));entry.pack(side="left",fill="x",expand=True,ipady=4)
        entry.after_idle(lambda:entry.xview_moveto(1) if entry.winfo_exists() else None)
        button(field,"Dosya seç",self.choose_config,state="disabled" if self.busy else "normal").pack(side="left",padx=(9,0))
        if self.cfg:
            desc=f'{self.cfg.label} · API {self.cfg.api_version} · {self.cfg.timezone} · Ariel {"açık" if self.cfg.ariel_enabled else "kapalı"}'
        else:desc="Ayar dosyası okunamadı: "+str(self.cfg_error or "Dosya seçin")
        wrap_label(config_row,desc,fg=MUTED if self.cfg else WARN,size=9).pack(fill="x",pady=(5,8))
        token_row=tk.Frame(form,bg=SURFACE);token_row.pack(fill="x",padx=15,pady=7)
        label(token_row,"SEC token",size=10,bold=True).pack(anchor="w",pady=(0,5))
        token_entry=ttk.Entry(token_row,textvariable=self.token,show="•",font=(FONT,12),state="disabled" if self.busy else "normal");token_entry.pack(fill="x",ipady=4)
        wrap_label(token_row,"SEC token kayıt edilmez; yalnız bu çalıştırma için kullanılır.",size=9).pack(fill="x",pady=(6,0))
        separator(form).pack(fill="x",padx=14,pady=(10,6))
        options=tk.Frame(form,bg=SURFACE);options.pack(fill="x",padx=15,pady=6)
        label(options,"Rapor seçenekleri",size=10,bold=True).pack(anchor="w",pady=(0,6))
        pdf_ready=importlib.util.find_spec("reportlab") is not None
        enabled=bool(self.cfg and self.cfg.pdf_enabled)
        if enabled:self.pdf.set(True)
        tk.Checkbutton(options,text="Yalnız log kaynağı envanteri",variable=self.inventory,bg=SURFACE,fg=INK,activebackground=SURFACE,activeforeground=INK,selectcolor=FIELD,font=(FONT,10),state="disabled" if self.busy else "normal").pack(anchor="w",pady=2)
        tk.Checkbutton(options,text="PDF raporu da üret",variable=self.pdf,bg=SURFACE,fg=INK,activebackground=SURFACE,activeforeground=INK,selectcolor=FIELD,font=(FONT,10),state="normal" if pdf_ready and not enabled and not self.busy else "disabled").pack(anchor="w",pady=2)
        if not pdf_ready:wrap_label(form,"ReportLab kurulu değil. HTML ve JSON üretilebilir; PDF için README'deki kurulumu tamamlayın.",fg=WARN,size=9).pack(fill="x",padx=15,pady=(0,8))
        button(form,"Canlı rapor oluştur",lambda:self.start_job(False),primary=True,state="normal" if self.cfg and not self.busy else "disabled").pack(anchor="w",padx=15,pady=(8,16))
        sidebar=tk.Frame(split,bg=BG);sidebar.grid(row=0,column=1,sticky="nsew",padx=(6,0))
        status=card(sidebar);status.pack(fill="x",pady=(0,12))
        self._section_title(status,"İşlem durumu")
        state=tk.Frame(status,bg=SURFACE);state.pack(fill="x",padx=14,pady=(6,2))
        status_text,status_color=("Çalışıyor",ACCENT) if self.busy else {0:("Tamamlandı",GOOD),2:("Kısmi veri",WARN),1:("Başarısız",BAD),None:("Hazır",GOOD)}.get(self.last_job_code,("Durduruldu",BAD))
        self._status_badge(state,status_text,status_color).pack(anchor="w")
        msg=label(status,textvariable=self.worker_status,fg=MUTED,size=10,wraplength=240);msg.pack(fill="x",padx=14,pady=(8,14))
        status.bind("<Configure>",lambda e:msg.configure(wraplength=max(150,e.width-30)))
        demo=card(sidebar);demo.pack(fill="x",pady=(0,12))
        self._section_title(demo,"Çevrimdışı demo","Sentetik verilerle çalışır; QRadar bağlantısı ve SEC token gerekmez.")
        button(demo,"Demo raporu oluştur",lambda:self.start_job(True),state="disabled" if self.busy else "normal").pack(anchor="w",padx=14,pady=(5,14))
        outputs=card(sidebar);outputs.pack(fill="x")
        self._section_title(outputs,"Rapor hedefi")
        output_text="Geçerli bir ayar dosyası seçin."
        if self.cfg:
            try:
                output_text="Proje / "+self.cfg.output_dir.relative_to(self.project).as_posix()
            except ValueError:
                output_text=str(self.cfg.output_dir)
        wrap_label(outputs,output_text,fg=INK,size=9).pack(fill="x",padx=14,pady=(3,8))
        separator(outputs).pack(fill="x",padx=14,pady=(1,7))
        label(outputs,"HTML ve JSON",size=10,bold=True).pack(anchor="w",padx=14)
        label(outputs,"PDF: "+("Paket kurulu" if pdf_ready else "Paket eksik"),size=9,fg=GOOD if pdf_ready else WARN).pack(anchor="w",padx=14,pady=(4,13))

    def choose_config(self):
        if self.busy:return
        path=filedialog.askopenfilename(parent=self.root,initialdir=str(self.project/"config"),filetypes=[("TOML ayarları","*.toml"),("Tüm dosyalar","*")])
        if path:
            self.cfg_path.set(path);self.token.set("");self.pdf.set(False);self.refresh(select_latest=True);self.show("run",clear_token=False)

    def start_job(self,demo):
        if self.busy:return
        if not demo and not self.cfg:
            messagebox.showwarning("Ayar gerekli","Geçerli QRadar TOML ayar dosyasını seçin.",parent=self.root);return
        token=self.token.get().strip(); self.token.set("")
        token_env=self.cfg.token_env if self.cfg else "QRADAR_SEC_TOKEN"
        if not demo and not token and not os.environ.get(token_env):
            messagebox.showwarning("SEC token gerekli","Canlı rapor için SEC token'ı maskeli alana girin.",parent=self.root);return
        pdf=bool(self.pdf.get())
        if demo and not importlib.util.find_spec("reportlab"):pdf=False
        self.busy=True; self.last_job_code=None; self.status.set("Rapor oluşturuluyor…");self.worker_status.set("Çalışıyor. Veri toplama ve raporlama tamamlanana kadar pencereyi açık bırakın.")
        args=(self.project,Path(self.cfg_path.get()))
        inventory=bool(self.inventory.get())
        def worker(secret):
            try:
                result=execute_job(*args,token_env=token_env,token=secret,demo=demo,pdf=pdf,inventory=inventory)
            except Exception:
                result=JobResult(1,"Yerel rapor süreci beklenmedik biçimde sonlandı.")
            self.jobs.put((demo,result))
        Thread(target=worker,args=("" if demo else token,),daemon=True).start()
        self.show("run",clear_token=False);self.root.after(150,self.poll_job)

    def poll_job(self):
        try:demo,result=self.jobs.get_nowait()
        except Empty:self.root.after(150,self.poll_job);return
        self.busy=False;self.last_job_code=result.code;self.worker_status.set(result.message)
        self.status.set({0:"Rapor tamamlandı",2:"Rapor tamamlandı • kısmi veri",1:"Rapor işlemi başarısız veya veri yok"}.get(result.code,"Rapor işlemi durdu"))
        self.refresh(select_latest=True,mode="demo" if demo else "live")
        self.show("dashboard" if result.code in (0,2) and self.selected else "run")

    def close(self):
        if self.busy:
            messagebox.showinfo("Rapor oluşturuluyor","İşlem tamamlanmadan pencereyi kapatmayın.",parent=self.root);return
        self.token.set("");self.root.destroy()


def launch(config_path=None, project=None):
    root=tk.Tk()
    app=HealthApp(root,project=project,config_path=config_path)
    root.mainloop()
    return 0
