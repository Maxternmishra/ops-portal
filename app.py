import io
import re
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

st.set_page_config(page_title="Battery Smart Ops Portal", page_icon="🔋", layout="wide")

DB_PATH = "ops.db"
IST = ZoneInfo("Asia/Kolkata")

T_COLS = ["ticket_id", "usc", "ticket_type", "status", "created_at",
          "first_seen", "last_seen", "status_changed_at"]
H_COLS = ["ticket_id", "usc", "old_status", "new_status", "changed_at"]
L_COLS = ["item_id", "station", "zone", "in_time", "out_time", "synced_at"]
S_COLS = ["ts", "kind", "active", "breached", "approaching"]
TABLES = {"tickets": T_COLS, "history": H_COLS, "battery_live": L_COLS,
          "charger_live": L_COLS, "snap_log": S_COLS}

# (field, label, required)
FIELDS = {
    "tickets": [("ticket_id", "Ticket ID *", 1), ("usc", "USC / TF *", 1), ("ticket_type", "Ticket type", 0),
                ("status", "Status *", 1), ("created_at", "Created date", 0)],
    "live": [("item_id", "Battery / Charger ID", 0), ("station", "Station / Partner *", 1), ("zone", "Zone", 0),
             ("in_time", "In-service time *", 1), ("out_time", "Out / returned time", 0)],
}
GUESS = {
    "ticket_id": ["ticket id", "ticket_id", "ticket no", "ticket number", "task id", "ticket", "id"],
    "usc": ["usc", "tf", "station", "entity", "partner", "station name", "assigned to"],
    "ticket_type": ["ticket type", "type", "category", "sub category", "issue type", "issue", "task type"],
    "status": ["ticket status", "status", "state"],
    "created_at": ["created at", "created_at", "created on", "created date", "created", "creation time", "date"],
    "item_id": ["battery id", "charger id", "battery no", "charger no", "serial", "battery", "charger", "id"],
    "station": ["station name", "station", "partner", "entity", "usc", "tf"],
    "zone": ["zone", "cluster", "area"],
    "in_time": ["in service", "service in", "in time", "in_time", "start", "picked", "created", "time"],
    "out_time": ["out time", "out_time", "service out", "returned", "completed", "end", "closed"],
}


def now_ist():
    return datetime.now(IST).replace(tzinfo=None)


def secret(key, default=None):
    try:
        return st.secrets[key] if key in st.secrets else default
    except Exception:  # no secrets.toml (local run)
        return default


# ---------------------------------------------------------------- storage
class SqliteStore:
    name = "Local SQLite (ops.db)"

    def load(self, name):
        con = sqlite3.connect(DB_PATH)
        try:
            df = pd.read_sql(f"select * from {name}", con)
        except Exception:
            df = pd.DataFrame(columns=TABLES[name])
        con.close()
        return df.reindex(columns=TABLES[name]).fillna("").astype(str)

    def save(self, name, df):
        con = sqlite3.connect(DB_PATH)
        df.to_sql(name, con, if_exists="replace", index=False)
        con.close()


class SheetStore:
    """Permanent storage in a private Google Sheet (needed on Streamlit Cloud)."""
    name = "Google Sheet (permanent)"

    def __init__(self):
        import gspread
        gc = gspread.service_account_from_dict(dict(secret("gcp")))
        self.sh = gc.open(secret("store_sheet"))

    def _ws(self, name):
        try:
            return self.sh.worksheet(f"{name}_store")
        except Exception:
            return self.sh.add_worksheet(f"{name}_store", rows=1000, cols=12)

    def load(self, name):
        rows = self._ws(name).get_all_records()
        df = pd.DataFrame(rows, columns=TABLES[name]) if rows else pd.DataFrame(columns=TABLES[name])
        return df.fillna("").astype(str)

    def save(self, name, df):
        ws = self._ws(name)
        ws.clear()
        ws.update([df.columns.tolist()] + df.astype(str).values.tolist())


@st.cache_resource
def get_store():
    if secret("gcp") and secret("store_sheet"):
        try:
            return SheetStore()
        except Exception as e:
            st.sidebar.error(f"Sheet store failed, using local: {e}")
    return SqliteStore()


store = get_store()


def get(name):
    k = f"df_{name}"
    if k not in st.session_state:
        st.session_state[k] = store.load(name)
    return st.session_state[k]


def put(name, df):
    df = df.reindex(columns=TABLES[name]).fillna("").astype(str)
    store.save(name, df)
    st.session_state[f"df_{name}"] = df


# ---------------------------------------------------------------- helpers
def norm_status(s):
    s = str(s).lower()
    if "reject" in s or "cancel" in s:
        return "Rejected"
    if any(k in s for k in ("close", "resolv", "done", "complete")):
        return "Closed"
    return "Open"


def parse_text(text):
    head = text.strip().splitlines()[0]
    sep = "\t" if "\t" in head else (";" if head.count(";") > head.count(",") else ",")
    return pd.read_csv(io.StringIO(text), dtype=str, sep=sep)


def read_any(file=None, text=None, url=None):
    if file is not None:
        if file.name.lower().endswith((".xlsx", ".xls")):
            return pd.read_excel(file, dtype=str)
        return parse_text(file.getvalue().decode("utf-8-sig", errors="replace"))
    if text and text.strip():
        return parse_text(text)
    if url:
        m = re.search(r"/spreadsheets/d/([\w-]+)", url)
        if m:
            g = re.search(r"gid=(\d+)", url)
            url = f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=csv" + (
                f"&gid={g.group(1)}" if g else "")
        return pd.read_csv(url, dtype=str)
    return None


def guess_col(cols, field):
    low = {c.lower().strip(): c for c in cols}
    for g in GUESS[field]:
        if g in low:
            return low[g]
    for g in GUESS[field]:
        for k, c in low.items():
            if g in k:
                return c
    return None


def upsert(tickets, history, inc):
    now = now_ist().strftime("%Y-%m-%d %H:%M")
    cur = {r["ticket_id"]: r for r in tickets.to_dict("records")}
    hist = history.to_dict("records")
    new = changed = 0
    for r in inc.to_dict("records"):
        tid = r["ticket_id"]
        if tid in cur:
            old = cur[tid]
            if old["status"] != r["status"]:
                hist.append(dict(ticket_id=tid, usc=r["usc"] or old["usc"], old_status=old["status"],
                                 new_status=r["status"], changed_at=now))
                old["status"], old["status_changed_at"] = r["status"], now
                changed += 1
            for k in ("usc", "ticket_type", "created_at"):
                if r[k]:
                    old[k] = r[k]
            old["last_seen"] = now
        else:
            cur[tid] = {**r, "first_seen": now, "last_seen": now, "status_changed_at": now}
            hist.append(dict(ticket_id=tid, usc=r["usc"], old_status="", new_status=r["status"], changed_at=now))
            new += 1
    return (pd.DataFrame(list(cur.values()), columns=T_COLS).fillna(""),
            pd.DataFrame(hist, columns=H_COLS).fillna(""), new, changed)


def status_table(df, by):
    p = df.pivot_table(index=by, columns="status", values="ticket_id", aggfunc="count", fill_value=0)
    for c in ("Open", "Closed", "Rejected"):
        if c not in p:
            p[c] = 0
    p = p[["Open", "Closed", "Rejected"]]
    p["Total"] = p.sum(axis=1)
    return p.sort_values("Total", ascending=False)


def live_frame(kind, sla, warn):
    df = get(f"{kind.lower()}_live").copy()
    if df.empty:
        return df.assign(kind=kind, hours=np.nan, state=[])
    df = df[df["out_time"].str.strip() == ""].copy()  # still in service
    t = pd.to_datetime(df["in_time"], errors="coerce", dayfirst=True)
    df["hours"] = (now_ist() - t).dt.total_seconds() / 3600
    df["zone"] = df["zone"].replace("", "No zone")
    df["state"] = np.select([df.hours >= sla, df.hours >= warn], ["Breached", "Approaching"], "OK")
    df["kind"] = kind
    return df


# ---------------------------------------------------------------- sidebar
st.sidebar.header("⚙ Settings")
SLA = st.sidebar.number_input("SLA (hours)", 1.0, 48.0, 6.0, 0.5)
WARN = st.sidebar.number_input("Warning from (hours)", 0.5, SLA, min(4.0, SLA), 0.5)
st.sidebar.caption(f"Storage: {store.name}")
if isinstance(store, SqliteStore):
    st.sidebar.warning("Local storage. Streamlit Cloud restart par data ud jata hai, "
                       "wahan Google Sheet store (README) lagao.")

st.title("🔋 Battery Smart — Live Ops, SLA & Ticket Portal")
tickets, history = get("tickets"), get("history")
tab_live, tab_tix, tab_usc, tab_add, tab_all = st.tabs(
    ["🔥 Live Ops (Battery / Charger)", "🎫 Tickets", "🔎 USC / TF History", "📥 Add Data", "🗂 Backup"])

# ---------------------------------------------------------------- live ops
with tab_live:
    live = pd.concat([live_frame("Battery", SLA, WARN), live_frame("Charger", SLA, WARN)], ignore_index=True)
    if live.empty:
        st.warning("Abhi battery/charger service data nahi hai. 'Add Data' tab se daalo.")
    else:
        zones = ["All zones"] + sorted(live["zone"].unique())
        z = st.selectbox("Zone", zones)
        d = live if z == "All zones" else live[live.zone == z]
        n, br, ap = len(d), int((d.state == "Breached").sum()), int((d.state == "Approaching").sum())
        ok_pct = round(100 * (n - br) / n, 1) if n else 0.0
        k = st.columns(4)
        k[0].metric("Active in service", n, border=True)
        k[1].metric(f"{SLA:g}h SLA breached", br, border=True)
        k[2].metric(f"Approaching ({WARN:g}-{SLA:g}h)", ap, border=True)
        k[3].metric(f"Within {SLA:g}h %", f"{ok_pct}%", border=True)
        bk = d.pivot_table(index="kind", columns="state", values="station", aggfunc="count", fill_value=0)
        for c in ("Breached", "Approaching", "OK"):
            if c not in bk:
                bk[c] = 0
        st.caption("Battery vs Charger")
        st.dataframe(bk[["Breached", "Approaching", "OK"]], width="stretch")

        st.subheader("Station wise")
        stn = d.pivot_table(index=["zone", "station"], columns="state", values="kind", aggfunc="count", fill_value=0)
        for c in ("Breached", "Approaching", "OK"):
            if c not in stn:
                stn[c] = 0
        stn["Active"] = stn[["Breached", "Approaching", "OK"]].sum(axis=1)
        stn["Max hours"] = d.groupby(["zone", "station"])["hours"].max().round(1)
        st.dataframe(stn[["Active", "Breached", "Approaching", "OK", "Max hours"]]
                     .sort_values(["Breached", "Approaching"], ascending=False), width="stretch")

        st.subheader("🚨 Breached items (sabse purane upar)")
        bd = d[d.state == "Breached"].sort_values("hours", ascending=False)
        st.dataframe(bd[["kind", "item_id", "station", "zone", "in_time", "hours"]].round({"hours": 1}),
                     width="stretch")

        sl = get("snap_log")
        if len(sl) > 1:
            st.subheader("Snapshot trend")
            s2 = sl.assign(breached=pd.to_numeric(sl.breached), active=pd.to_numeric(sl.active))
            st.line_chart(s2.groupby("ts")[["active", "breached"]].sum())

# ---------------------------------------------------------------- tickets
with tab_tix:
    if tickets.empty:
        st.warning("Abhi ticket data nahi hai. 'Add Data' tab se daalo.")
    else:
        f1, f2 = st.columns(2)
        types = sorted(x for x in tickets["ticket_type"].unique() if x)
        sel_t = f1.multiselect("Ticket type filter", types)
        sel_s = f2.multiselect("Status filter", ["Open", "Closed", "Rejected"])
        df = tickets.copy()
        if sel_t:
            df = df[df["ticket_type"].isin(sel_t)]
        if sel_s:
            df = df[df["status"].isin(sel_s)]
        k = st.columns(5)
        k[0].metric("Total tickets", len(df), border=True)
        for i, s in enumerate(("Open", "Closed", "Rejected")):
            k[i + 1].metric(s, int((df.status == s).sum()), border=True)
        k[4].metric("New today", int(df.first_seen.str.startswith(now_ist().strftime("%Y-%m-%d")).sum()), border=True)
        a, b = st.columns(2)
        with a:
            st.subheader("USC / TF wise")
            tbl = status_table(df, "usc")
            st.dataframe(tbl, width="stretch")
            st.bar_chart(tbl[["Open", "Closed", "Rejected"]])
        with b:
            st.subheader("Ticket type wise")
            dft = df.assign(ticket_type=df.ticket_type.replace("", "Unknown"))
            tt = status_table(dft, "ticket_type")
            st.dataframe(tt, width="stretch")
            st.bar_chart(tt[["Open", "Closed", "Rejected"]])
        st.subheader("USC / TF × Ticket type")
        st.dataframe(dft.pivot_table(index="usc", columns="ticket_type", values="ticket_id",
                                     aggfunc="count", fill_value=0), width="stretch")
        dd = pd.to_datetime(df["created_at"], errors="coerce", dayfirst=True).dt.date
        if dd.notna().any():
            st.subheader("Roz kitne tickets bane")
            st.line_chart(dd.value_counts().sort_index())

with tab_usc:
    if tickets.empty:
        st.warning("Pehle ticket data add karo.")
    else:
        u = st.selectbox("USC / TF chuno", sorted(tickets["usc"].unique()))
        du = tickets[tickets.usc == u]
        k = st.columns(4)
        k[0].metric("Total", len(du), border=True)
        for i, s in enumerate(("Open", "Closed", "Rejected")):
            k[i + 1].metric(s, int((du.status == s).sum()), border=True)
        st.dataframe(du.sort_values("first_seen", ascending=False), width="stretch")
        st.caption("Status change log (kaun sa ticket kab Open → Closed / Rejected hua)")
        st.dataframe(history[history.usc == u].sort_values("changed_at", ascending=False), width="stretch")

# ---------------------------------------------------------------- add data
with tab_add:
    ds = st.radio("Kaunsa data?", ["Tickets", "Battery service", "Charger service"], horizontal=True)
    group = "tickets" if ds == "Tickets" else "live"
    src = st.radio("Data kahan se?", ["Upload file", "Paste data", "Google Sheet link"], horizontal=True)
    raw = None
    try:
        if src == "Upload file":
            raw = read_any(file=st.file_uploader("CSV / Excel", type=["csv", "xlsx", "xls", "tsv"]))
        elif src == "Paste data":
            raw = read_any(text=st.text_area("Sheet se copy karke paste karo (header ke saath)", height=180))
        else:
            url = st.text_input("Google Sheet link (Anyone with link → Viewer)",
                                value=secret({"Tickets": "TICKET_SHEET_URL", "Battery service": "BATTERY_SHEET_URL",
                                              "Charger service": "CHARGER_SHEET_URL"}[ds], ""))
            if url and st.button("🔄 Sync now"):
                st.session_state.raw_url = read_any(url=url)
            raw = st.session_state.get("raw_url")
    except Exception as e:
        st.error(f"Data padh nahi paya: {e}")

    if raw is not None and len(raw):
        st.write(f"{len(raw)} rows mili. Columns match karo (* zaroori):")
        cols = ["— none —"] + list(raw.columns)
        mapping, cc = {}, st.columns(len(FIELDS[group]))
        for i, (f, label, _) in enumerate(FIELDS[group]):
            g = guess_col(raw.columns, f)
            mapping[f] = cc[i].selectbox(label, cols, index=cols.index(g) if g else 0, key=f"m_{group}_{f}_{abs(hash(tuple(raw.columns))) % 10**8}")
        st.dataframe(raw.head(8), width="stretch")
        if st.button("✅ Save karo", type="primary"):
            need = [f for f, _, r in FIELDS[group] if r]
            if any(mapping[f] == "— none —" for f in need):
                st.error("Star (*) wale columns zaroori hain.")
            else:
                inc = pd.DataFrame({f: (raw[mapping[f]].fillna("").astype(str).str.strip()
                                        if mapping[f] != "— none —" else "") for f, _, _ in FIELDS[group]})
                if group == "tickets":
                    inc = inc[inc["ticket_id"] != ""].drop_duplicates("ticket_id", keep="last")
                    inc["status"] = inc["status"].map(norm_status)
                    t, h, new, chg = upsert(tickets, history, inc)
                    put("tickets", t)
                    put("history", h)
                    st.success(f"{new} naye tickets add hue, {chg} ka status badla, baaki duplicate skip.")
                else:
                    kind = "Battery" if ds == "Battery service" else "Charger"
                    ts = now_ist().strftime("%Y-%m-%d %H:%M")
                    inc["synced_at"] = ts
                    put(f"{kind.lower()}_live", inc)  # live snapshot replaces the old one
                    lf = live_frame(kind, SLA, WARN)
                    log = pd.concat([get("snap_log"), pd.DataFrame([dict(
                        ts=ts, kind=kind, active=len(lf), breached=int((lf.state == "Breached").sum()),
                        approaching=int((lf.state == "Approaching").sum()))])], ignore_index=True)
                    put("snap_log", log)
                    st.success(f"{kind} live snapshot update ho gaya: {len(lf)} active items.")
                st.session_state.pop("raw_url", None)
                st.rerun()

# ---------------------------------------------------------------- backup
with tab_all:
    st.dataframe(tickets, width="stretch")
    c1, c2 = st.columns(2)
    c1.download_button("⬇ Tickets backup CSV", tickets.to_csv(index=False), "tickets_backup.csv")
    c2.download_button("⬇ History backup CSV", history.to_csv(index=False), "history_backup.csv")
    with st.expander("♻ Backup se restore (purana ticket store replace hoga)"):
        rt = st.file_uploader("tickets_backup.csv", type="csv", key="rt")
        rh = st.file_uploader("history_backup.csv", type="csv", key="rh")
        if rt and st.button("Restore"):
            put("tickets", pd.read_csv(rt, dtype=str))
            put("history", pd.read_csv(rh, dtype=str) if rh else pd.DataFrame(columns=H_COLS))
            st.rerun()
