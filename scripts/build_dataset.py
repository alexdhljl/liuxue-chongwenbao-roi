# -*- coding: utf-8 -*-
"""
数据管道：从美国教育部 College Scorecard 官方数据包（本地 zip）构建应用内置数据集。
用法: python3 scripts/build_dataset.py
输出: assets/us-edu-data.js  (window.EDU_DATA = {...})

口径：
- 院校层: 只保留 PREDDEG=3（主要授予学士学位）且本科生>=1000 的学校；
  按 MD_EARN_WNE_P10（入学10年后年薪中位数）降序取前 400 所。
- SAT 中位 50% 区间 = (SATVR25+SATMT25, SATVR75+SATMT75)；缺失时用 SAT_AVG ±70 近似。
- 专业层: CREDLEV=3（本科），按 CIP 两位前缀聚合 EARN_MDN_HI_2YR（毕业2年后年薪中位数），
  以 EARN_COUNT_WNE_HI_2YR 为权重做加权平均；隐私抑制值 PS 忽略。
"""
import zipfile, csv, io, json, os, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT, "美国高校数据")
INST_ZIP = os.path.join(DATA_DIR, "Most-Recent-Cohorts-Institution_06102026.zip")
FOS_ZIP = os.path.join(DATA_DIR, "Most-Recent-Cohorts-Field-of-Study_06102026.zip")
OUT = os.path.join(ROOT, "assets", "us-edu-data.js")

TOP_N = 400
MIN_UG = 1000

def num(v):
    if v is None: return None
    v = str(v).strip()
    if v in ("", "PS", "NULL", "PrivacySuppressed"): return None
    try: return float(v)
    except ValueError: return None

# ---------- 1. 院校层 ----------
WANT = ["UNITID","INSTNM","CITY","STABBR","CONTROL","PREDDEG","ADM_RATE",
        "SATVR25","SATVR75","SATMT25","SATMT75","SAT_AVG","COSTT4_A",
        "TUITIONFEE_IN","TUITIONFEE_OUT",
        "NPT4_PRIV","NPT4_PUB","NPT4_OTHER","MD_EARN_WNE_P10","DEBT_MDN",
        "UGDS","UGDS_NRA"]
CTL_ZH = {"1":"公","2":"私","3":"营利"}
rows = []
with zipfile.ZipFile(INST_ZIP) as z:
    with z.open("Most-Recent-Cohorts-Institution.csv") as f:
        r = csv.reader(io.TextIOWrapper(f, encoding="utf-8"))
        header = next(r)
        idx = {k: header.index(k) for k in WANT if k in header}
        for row in r:
            if row[idx["PREDDEG"]] != "3": continue
            ug = num(row[idx["UGDS"]])
            if ug is None or ug < MIN_UG: continue
            earn = num(row[idx["MD_EARN_WNE_P10"]])
            if earn is None: continue
            rows.append({k: row[i] for k, i in idx.items()})

rows.sort(key=lambda d: num(d["MD_EARN_WNE_P10"]), reverse=True)
rows = rows[:TOP_N]
print("入选院校:", len(rows))

schools = {}
out_schools = []
for d in rows:
    uid = d["UNITID"]
    vr25, mt25 = num(d["SATVR25"]), num(d["SATMT25"])
    vr75, mt75 = num(d["SATVR75"]), num(d["SATMT75"])
    if None not in (vr25, mt25, vr75, mt75):
        s25, s75 = int(vr25+mt25), int(vr75+mt75)
    else:
        avg = num(d["SAT_AVG"])
        s25, s75 = (int(avg-70), int(avg+70)) if avg else (None, None)
    ctl = CTL_ZH.get(d["CONTROL"], d["CONTROL"])
    npt = num(d["NPT4_PRIV"]) if ctl == "私" else (num(d["NPT4_PUB"]) if ctl == "公" else num(d["NPT4_OTHER"]))
    # 国际生口径年总成本：公立=州内总成本+州外学费差；其余直接用 COSTT4_A
    cost = num(d["COSTT4_A"])
    if ctl == "公" and cost is not None:
        t_in, t_out = num(d["TUITIONFEE_IN"]), num(d["TUITIONFEE_OUT"])
        if t_in is not None and t_out is not None and t_out > t_in:
            cost = cost + (t_out - t_in)
    intl = num(d["UGDS_NRA"])
    sch = {
        "u": uid, "n": d["INSTNM"], "city": d["CITY"], "st": d["STABBR"],
        "ctl": ctl,
        "adm": num(d["ADM_RATE"]),
        "s25": s25, "s75": s75,
        "cost": cost, "npt": npt,
        "earn": num(d["MD_EARN_WNE_P10"]),
        "debt": num(d["DEBT_MDN"]),
        "intl": round(intl*100, 1) if intl is not None else None,
        "ugd": int(num(d["UGDS"])),
        "m": {}
    }
    schools[uid] = sch
    out_schools.append(sch)

# ---------- 2. 专业层（本科，CIP 两位前缀，毕业2年后收入加权平均） ----------
agg = {}   # uid -> prefix -> [wsum, nsum]
with zipfile.ZipFile(FOS_ZIP) as z:
    with z.open("Most-Recent-Cohorts-Field-of-Study.csv") as f:
        r = csv.reader(io.TextIOWrapper(f, encoding="utf-8"))
        header = next(r)
        iu = header.index("UNITID"); ic = header.index("CIPCODE")
        il = header.index("CREDLEV"); ie = header.index("EARN_MDN_HI_2YR")
        in_ = header.index("EARN_COUNT_WNE_HI_2YR")
        for row in r:
            uid = row[iu]
            if uid not in schools or row[il] != "3": continue
            e = num(row[ie]); n = num(row[in_])
            if e is None or not n: continue
            p = row[ic][:2]
            a = agg.setdefault(uid, {}).setdefault(p, [0.0, 0.0])
            a[0] += e*n; a[1] += n

for uid, m in agg.items():
    schools[uid]["m"] = {p: round(a[0]/a[1]) for p, a in m.items() if a[1] > 0}

# ---------- 3. 输出 ----------
MAJOR_ZH = {
 "01":"农业","03":"自然资源","04":"建筑","09":"传播/新闻","11":"计算机科学",
 "13":"教育","14":"工程","16":"外语","22":"法律","23":"英语/文学",
 "26":"生物","27":"数学/统计","38":"哲学","40":"物理科学","42":"心理学",
 "44":"公共管理/社工","45":"社会科学","50":"视觉与表演艺术","51":"健康/医学",
 "52":"商科/管理","54":"历史"}
payload = {
  "meta": {
    "source": "U.S. Department of Education, College Scorecard (Most Recent Cohorts)",
    "updated": "2026-06-10",
    "fields": "院校层:ADM_RATE/SAT中位50%/COSTT4_A/NPT/MD_EARN_WNE_P10/DEBT_MDN/UGDS_NRA;专业层:EARN_MDN_HI_2YR(本科,CIP两位)",
    "n": len(out_schools)
  },
  "majorZh": MAJOR_ZH,
  "schools": out_schools
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("window.EDU_DATA = ")
    json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
    f.write(";\n")
print("写出:", OUT, os.path.getsize(OUT), "bytes")
