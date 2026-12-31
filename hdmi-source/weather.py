import json
from decimal import Decimal, ROUND_HALF_EVEN
import subprocess
import time
from datetime import datetime
from gi.repository import GLib

URL = "https://api.open-meteo.com/v1/forecast?latitude=39.90&longitude=116.40&current=temperature_2m,weather_code&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=Asia%2FShanghai&forecast_days=2"

def report(code):
    for limit, text in [(0,"晴"),(2,"多云"),(3,"阴"),(48,"雾"),(57,"毛毛雨"),
                        (67,"雨"),(77,"雪"),(82,"阵雨"),(86,"阵雪"),(99,"雷雨")]:
        if code <= limit:
            return text
    return ""

# HJ 633-2026, Table 3. CO breakpoints are in tenths of mg/m3.
LEVELS = (0, 50, 100, 150, 200, 300, 400, 500)
BREAKS = {
    "sulphur_dioxide": (0,150,500,650,800),
    "nitrogen_dioxide": (0,100,200,700,1200,2340,3090,3840),
    "carbon_monoxide": (0,50,100,350,600,900,1200,1500),
    "ozone": (0,160,200,300,400,800,1000,1200),
    "pm10": (0,50,120,250,350,420,500,600),
    "pm2_5": (0,35,60,115,150,250,350,500),
}
AIR = ("https://air-quality-api.open-meteo.com/v1/air-quality?latitude=39.90&longitude=116.40"
       "&timezone=Asia%2FShanghai&current=" + ",".join(BREAKS))

def subindex(key, raw):
    if not isinstance(raw, (float, int)) or raw < 0:
        raise ValueError("invalid concentration")
    divisor = 100 if key == "carbon_monoxide" else 1
    v = int((Decimal(str(raw))/divisor).to_integral_value(rounding=ROUND_HALF_EVEN))
    limits = BREAKS[key]
    for i, high in enumerate(limits[1:]):
        if v <= high:
            low = limits[i]
            span = high - low
            return LEVELS[i] + ((v-low)*(LEVELS[i+1]-LEVELS[i])+span-1)//span
    return LEVELS[len(limits)-1]

def fetch(url):
    cmd = ["curl", "-fsS", "--connect-timeout", "4", "--max-time", "12"]
    raw = subprocess.check_output(cmd + ["--noproxy", "*", url], stderr=subprocess.DEVNULL)
    data = json.loads(raw)
    stamp = datetime.fromisoformat(data["current"]["time"])
    if abs((datetime.now()-stamp).total_seconds()) > 7200:
        raise ValueError("stale")
    return data, stamp

def forecast():
    data, stamp = fetch(URL)
    now, day = data["current"], data["daily"]
    if day["time"][0] != datetime.now().date().isoformat():
        raise ValueError("wrong day")
    def temps(i):
        low, high = [round(day["temperature_2m_"+k][i]) for k in ("min","max")]
        return f"{low}° / {high}°"
    reading = f'{report(now["weather_code"])}  {round(now["temperature_2m"])}°C'
    return (reading, temps(0), report(day["weather_code"][1]), temps(1)), stamp

def air():
    data, stamp = fetch(AIR)
    if any(data["current_units"][k] != "μg/m³" for k in BREAKS):
        raise ValueError("unexpected units")
    value = max(subindex(k, data["current"][k]) for k in BREAKS)
    for limit, name, color in [(50,"优","#88ffc2"), (100,"良","#ffe57c"),
            (150,"轻度污染","#ffb36a"), (200,"中度污染","#ff8787"),
            (300,"重度污染","#e4aaff"), (500,"严重污染","#ff87b3")]:
        if value <= limit:
            return (f"{value}  {name}", color), stamp

def run(update, source=forecast):
    last = None
    while True:
        try:
            last = source()
            GLib.idle_add(update, *last[0])
            now = datetime.now()
            time.sleep(min(900, 86400-now.hour*3600-now.minute*60-now.second))
        except (OSError, subprocess.SubprocessError, ValueError, TypeError, IndexError, KeyError):
            now = datetime.now()
            if last and last[1].date()==now.date() and (now-last[1]).total_seconds()<7200:
                GLib.idle_add(update, *last[0], last[1].strftime("%H:%M 更新"))
            else:
                GLib.idle_add(update)
            time.sleep(120)
