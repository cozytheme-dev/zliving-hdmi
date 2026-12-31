import calendar
import sys
from functools import lru_cache
from pathlib import Path
from gi.repository import Gtk

sys.path.insert(0, str(Path(__file__).with_name("vendor")))
sys.path.insert(0, str(Path(__file__).with_name("lunar150.zip")))
from lunar_python import Solar
from lunar_python.util import HolidayUtil
sys.path.pop(0)
sys.path.pop(0)

STYLE = b"""
#calendar {background:rgba(8,22,30,.50);border-radius:8px;padding:12px 18px;}
window.compact #calendar {padding:10px;}
#calendar label {font:20px sans-serif;color:#fafafa;text-shadow:none;}
#calendar button {padding:0;border:0;background:transparent;color:white;min-height:0;min-width:0;}
#calendar button:hover {background:rgba(255,255,255,.2);}
#calendar #selected {background:rgba(27,132,125,.94);}
#calendar #today {box-shadow:inset 0 0 0 2px #7ce8d9;}
#calendar #heading {font:bold 26px sans-serif;}
#calendar #lunar {font:bold 22px sans-serif;color:#ffe1a5;}
#calendar #sub {color:#c7d8e2;font-size:19px;}
window.compact #calendar label {font-size:14px;}
window.compact #calendar #heading {font-size:18px;}
window.compact #calendar #lunar {font-size:15px;}
window.compact #calendar #sub {font-size:14px;}
"""

@lru_cache(maxsize=100)
def details(day):
    args = day.year, day.month, day.day
    solar = Solar.fromYmd(*args)
    lunar = solar.getLunar()
    holiday = HolidayUtil.getHoliday(*args)
    term = lunar.getJieQi()
    festivals = lunar.getFestivals() + solar.getFestivals()
    if term == "清明":
        festivals.insert(0, "清明节")
    if holiday and not holiday.isWork():
        festivals.append(holiday.getName())
    name = next(iter(festivals), term)
    note = "班" if holiday and holiday.isWork() else ""
    return lunar, name, note

class MonthView(Gtk.Box):
    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.set_name("calendar")
        self.set_halign(Gtk.Align.START)
        self.today = None
        self.grid = Gtk.Grid(column_homogeneous=True)
        self.add(self.grid)
        self.add(Gtk.Separator())
        self.almanac = Gtk.Grid(column_homogeneous=True,row_spacing=3)
        self.add(self.almanac)
        self.fields = []
        for name in ("heading","lunar","sub","sub","yi","ji"):
            i = len(self.fields)
            label = Gtk.Label(xalign=0 if i%2==0 else 1)
            label.set_name(name)
            self.almanac.attach(label,i%2,i//2,1,1)
            self.fields.append(label)
        for col,icon,delta in [(0,"go-previous-symbolic",-1),(6,"go-next-symbolic",1)]:
            btn = Gtk.Button.new_from_icon_name(icon,Gtk.IconSize.LARGE_TOOLBAR)
            btn.connect("clicked",lambda _,n=delta:self.shift(n))
            self.grid.attach(btn,col,0,1,1)
        self.title = Gtk.Button()
        self.title.connect("clicked",lambda _:self.select(self.today))
        self.grid.attach(self.title,1,0,5,1)
        self.cells = []
        for col,text in enumerate("一二三四五六日"):
            label = Gtk.Label(label=text)
            label.set_name("sub")
            self.grid.attach(label,col,1,1,1)
        for i in range(42):
            btn = Gtk.Button()
            btn.add(Gtk.Label(justify=Gtk.Justification.CENTER))
            btn.connect("clicked",lambda b:self.select(b.day))
            self.grid.attach(btn,i%7,2+i//7,1,1)
            self.cells.append(btn)

    def resize_for(self, compact):
        self.set_spacing(4 if compact else 8)
        self.grid.set_size_request(448 if compact else 602,-1)
        self.compact = compact
        self.space_rows()
        self.grid.set_column_spacing(2)
        self.title.set_size_request(-1,26 if compact else 38)

    def space_rows(self):
        rows = getattr(self, "week_count", 6)
        self.grid.set_row_spacing((2 if rows < 6 else 0) if self.compact else {4:17,5:10,6:4}[rows])

    def update(self, today):
        if self.today != today:
            self.today = today
            self.select(today)

    def shift(self, delta):
        year, month = divmod(self.selected.year*12+self.selected.month-1+delta,12)
        if 1901 <= year <= 2099:
            self.select(self.selected.replace(year=year,month=month+1,day=1))

    def select(self, day):
        self.selected = day
        self.title.set_label(f"{day.year} 年  {day.month} 月")
        self.title.get_child().set_name("heading")
        weeks = calendar.Calendar().monthdatescalendar(day.year,day.month)
        self.week_count = len(weeks)
        self.space_rows()
        dates = [d for week in weeks for d in week]
        for i,btn in enumerate(self.cells):
            if i >= len(dates) or dates[i].month != day.month:
                btn.set_no_show_all(True)
                btn.hide()
                continue
            d = btn.day = dates[i]
            lunar, festival, note = details(d)
            text = festival or (lunar.getMonthInChinese()+"月" if lunar.getDay()==1 else lunar.getDayInChinese())
            fg = "#ffe099" if festival else "#d4e3e9"
            num = "#9de9dc" if i%7 >= 5 else "#ffffff"
            btn.set_name("selected" if d==day else "today" if d==self.today else "day")
            btn.get_child().set_markup(f'<b><span foreground="{num}">{d.day}{note}</span></b>\n<span size="small" foreground="{fg}">{text}</span>')
            btn.set_no_show_all(False)
            btn.show_all()
        l,festival,note = details(day)
        title,lunar,year,clash,yi,ji = self.fields
        title.set_text(("今日黄历" if day==self.today else f"{day.month}月{day.day}日") + ("   "+festival if festival else "") + ("   补班" if note else ""))
        lunar.set_text("农历 "+l.getMonthInChinese()+"月"+l.getDayInChinese())
        year.set_text(f"{l.getYearInGanZhi()}年  {l.getMonthInGanZhi()}月  {l.getDayInGanZhi()}日")
        clash.set_text(f"{l.getZhiXing()}日   冲{l.getDayChongDesc()}   煞{l.getDaySha()}")
        for label,prefix,color,items in [(yi,"宜","#91efcb",l.getDayYi()),(ji,"忌","#ffad9c",l.getDayJi())]:
            values = "  ".join(items[:3])
            label.set_markup(f'<span foreground="{color}"><b>{prefix}</b></span>   {values}')
