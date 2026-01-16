from flask import Flask, request, render_template_string, redirect, url_for, Response, session
import sqlite3
from datetime import datetime
import hashlib
import csv
import io
import os

app = Flask(__name__)

# ✅ Railway 배포용: 환경변수 우선
app.secret_key = os.environ.get("SECRET_KEY", "CHANGE_THIS_TO_A_RANDOM_STRING_12345")
HR_PIN = os.environ.get("HR_PIN", "8564")

# --------------------
# 등급 표시(화면용) - 저장 값은 S/A/B/C/D 그대로
# --------------------
GRADES = ["S", "A", "B", "C", "D"]
GRADE_LABELS = {
    "S": "S (탁월)",
    "A": "A (우수)",
    "B": "B (충족)",
    "C": "C (개선)",
    "D": "D (미흡)"
}

# --------------------
# STYLE
# --------------------
STYLE = """
<style>
body { font-family: Arial, sans-serif; margin: 32px; max-width: 980px; }
h1 { margin-bottom: 6px; }
.card { border: 1px solid #ddd; border-radius: 12px; padding: 16px; margin: 12px 0; }
label { display:block; margin-top: 10px; font-weight: 600;}
input, select, textarea { width: 100%; padding: 10px; margin-top: 6px; border-radius: 10px; border: 1px solid #ccc; }
textarea { height: 220px; }
.row { display:flex; gap:12px; }
.row > div { flex:1; }
.btn { display:inline-block; padding: 10px 14px; border-radius: 10px; border: 0; cursor:pointer; }
.primary { background: #111; color: white; }
a { text-decoration: none; }
.small { color:#666; font-size: 12px; }
.warn { color:#b00020; font-weight: 600; }
.kpi { display:flex; gap:12px; flex-wrap:wrap; }
.kpi .box { border:1px solid #eee; border-radius:12px; padding:12px; min-width:220px; }

/* ✅ 긴 글(공백 없는 문자열 포함)이 박스 밖으로 튀지 않게 */
.textbox { white-space: pre-wrap; overflow-wrap:anywhere; word-break:break-word; }
</style>
"""

# --------------------
# DEPARTMENTS
# --------------------
DEPARTMENTS = [
    "경영기획파트", "인사파트", "재무팀(재무파트)", "재무팀(글로벌파트)",
    "정보전략팀", "정보전략팀(개발파트)", "영업지원파트", "영업기획팀",
    "W&D파트", "W&D파트(부산물류센터)",
    "영업팀(영업1파트)", "영업팀(영업2파트)", "영업팀(영업3파트)", "영업팀(영업4파트)",
    "영업팀(부산지점)",
    "CS팀", "CS팀(항공파트)", "CS팀(해상1파트)", "CS팀(해상2파트)", "CS팀(해상3파트)",
    "인도법인", "유럽법인", "태국법인", "인도네시아법인"
]

# --------------------
# DB
# --------------------
# ✅ Railway 배포용: Volume을 /data 로 붙이고, DB_PATH를 /data/reviews.db로 사용 권장
DB = os.environ.get("DB_PATH", "/data/reviews.db")


def db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn


def hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.encode("utf-8")).hexdigest()


def init_db():
    conn = db()

    # 본인평가
    conn.execute("""
    CREATE TABLE IF NOT EXISTS self_reviews (
        employee_id TEXT PRIMARY KEY,
        pin_hash TEXT NOT NULL,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        name TEXT NOT NULL,
        position TEXT NOT NULL,
        department TEXT NOT NULL,
        job_summary TEXT NOT NULL,

        -- 입력은 통합 textarea로 받고, 기존 컬럼은 유지(레거시 호환)
        performance TEXT NOT NULL,
        performance_evidence TEXT NOT NULL,
        competency TEXT NOT NULL,
        competency_evidence TEXT NOT NULL,

        -- 본인평가 등급(추가)
        self_perf_grade TEXT,
        self_comp_grade TEXT
    )
    """)

    # 직원 매핑(팀/파트/평가자 사번)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS employees (
        employee_id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        team TEXT NOT NULL,
        part TEXT,
        part_lead_id TEXT,
        team_lead_id TEXT NOT NULL
    )
    """)

    # 평가자(파트장/팀장) 계정: 사번 + PIN(해시)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS reviewers (
        reviewer_id TEXT PRIMARY KEY,
        pin_hash TEXT NOT NULL
    )
    """)

    # 1차 평가(파트장)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS reviews_l1 (
        employee_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        reviewer_id TEXT NOT NULL,
        perf_grade TEXT,
        comp_grade TEXT,
        final_grade TEXT,
        final_reason TEXT
    )
    """)

    # 2차 평가(팀장)
    conn.execute("""
    CREATE TABLE IF NOT EXISTS reviews_l2 (
        employee_id TEXT PRIMARY KEY,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        reviewer_id TEXT NOT NULL,
        perf_grade TEXT,
        comp_grade TEXT,
        final_grade TEXT,
        final_reason TEXT
    )
    """)

    conn.commit()
    conn.close()


init_db()


def add_column_if_missing(table, column, coltype):
    conn = db()
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
        conn.commit()
    conn.close()


for t in ["reviews_l1", "reviews_l2"]:
    add_column_if_missing(t, "perf_grade", "TEXT")
    add_column_if_missing(t, "comp_grade", "TEXT")
    add_column_if_missing(t, "final_grade", "TEXT")
    add_column_if_missing(t, "final_reason", "TEXT")

add_column_if_missing("self_reviews", "self_perf_grade", "TEXT")
add_column_if_missing("self_reviews", "self_comp_grade", "TEXT")

# --------------------
# 권한 체크
# --------------------
def require_hr():
    if not session.get("hr_authed"):
        return redirect(url_for("hr_login"))
    return None


def require_reviewer():
    if not session.get("reviewer_authed") or not session.get("reviewer_id"):
        return redirect(url_for("reviewer_login"))
    return None


# --------------------
# 공용 유틸
# --------------------
def rv(r, key, default=""):
    """sqlite3.Row 안전 접근 (없거나 None이면 default)"""
    if r is None:
        return default
    try:
        v = r[key]
    except Exception:
        return default
    return default if v is None else v


def pct(done, total):
    if total <= 0:
        return "0%"
    return f"{round(done * 100 / total)}%"


def build_combined_text(main_text: str, evidence_text: str) -> str:
    main_text = (main_text or "").strip()
    evidence_text = (evidence_text or "").strip()
    if not evidence_text:
        return main_text
    if not main_text:
        return "[판단근거]\n" + evidence_text
    return (main_text + "\n\n[판단근거]\n" + evidence_text).strip()


def label_grade(g: str) -> str:
    g = (g or "").strip()
    return GRADE_LABELS.get(g, "")


# --------------------
# HR 요약 계산
# --------------------
def compute_hr_summary():
    conn = db()

    total_emp = conn.execute("SELECT COUNT(*) AS c FROM employees").fetchone()["c"]

    # 1차는 '파트 있는 직원'만 대상
    l1_required = conn.execute("""
        SELECT COUNT(*) AS c
        FROM employees
        WHERE part IS NOT NULL AND TRIM(part) <> ''
          AND part_lead_id IS NOT NULL AND TRIM(part_lead_id) <> ''
    """).fetchone()["c"]

    l1_done = conn.execute("""
        SELECT COUNT(*) AS c
        FROM employees e
        JOIN reviews_l1 r ON e.employee_id = r.employee_id
        WHERE e.part IS NOT NULL AND TRIM(e.part) <> ''
          AND e.part_lead_id IS NOT NULL AND TRIM(e.part_lead_id) <> ''
    """).fetchone()["c"]

    # 2차는 전체 직원 대상
    l2_required = total_emp
    l2_done = conn.execute("""
        SELECT COUNT(*) AS c
        FROM employees e
        JOIN reviews_l2 r ON e.employee_id = r.employee_id
    """).fetchone()["c"]

    # 최종등급(2차 기준) 분포
    dist = {"S": 0, "A": 0, "B": 0, "C": 0, "D": 0, "미평가": 0}
    rows = conn.execute("""
        SELECT e.employee_id, r2.final_grade
        FROM employees e
        LEFT JOIN reviews_l2 r2 ON e.employee_id = r2.employee_id
    """).fetchall()
    for r in rows:
        g = r["final_grade"]
        if g in ["S", "A", "B", "C", "D"]:
            dist[g] += 1
        else:
            dist["미평가"] += 1

    conn.close()

    return {
        "total_emp": total_emp,
        "l1_required": l1_required,
        "l1_done": l1_done,
        "l1_rate": pct(l1_done, l1_required),
        "l2_required": l2_required,
        "l2_done": l2_done,
        "l2_rate": pct(l2_done, l2_required),
        "dist": dist
    }


# --------------------
# TEMPLATES
# --------------------
HOME = """
{{ style|safe }}
<h1>2025년 인사평가</h1>
<p class="small">유수로지스틱스</p>

<div class="card">
  <h3>본인평가 제출</h3>
  <p class="small">처음 제출하는 경우</p>
  <a class="btn primary" href="/self">본인평가 작성</a>
</div>

<div class="card">
  <h3>본인평가 수정</h3>
  <p class="small">이미 제출했다면 사번 + PIN으로 수정 가능합니다.</p>
  <form method="post" action="/verify">
    <label>사번</label>
    <input name="employee_id" required placeholder="예: 26A12345">
    <label>4자리 PIN</label>
    <input name="pin" maxlength="4" required placeholder="예: 1234">
    <button class="btn primary" style="margin-top:10px;" type="submit">수정하기</button>
  </form>
</div>
"""

FORM = """
{{ style|safe }}
<h1>{{ title }}</h1>
<p class="small">작성 원칙: 사실·사례·결과 중심 / 추상적 표현(열심히 등) 지양</p>
{% if message %}<p class="warn">{{ message }}</p>{% endif %}

<form method="post">
  <div class="row">
    <div>
      <label>이름</label>
      <input name="name" value="{{ row['name'] if row else '' }}" required>
    </div>
    <div>
      <label>직급</label>
      <input name="position" value="{{ row['position'] if row else '' }}" required placeholder="예: 사원, 대리, 과장, 차장, 부장">
    </div>
  </div>

  <div class="row">
    <div>
      <label>사번</label>
      <input name="employee_id" value="{{ employee_id }}" {{ 'readonly' if is_edit else '' }} required placeholder="예: 26A12345">
      <p class="small">※ 사번은 저장 키로 사용됩니다. 수정 화면에서는 변경할 수 없습니다.</p>
    </div>
    <div>
      <label>부서</label>
      <select name="department" required>
        <option value="">부서를 선택하세요</option>
        {% for d in departments %}
          <option value="{{ d }}" {% if row and row['department']==d %}selected{% endif %}>{{ d }}</option>
        {% endfor %}
      </select>
    </div>
  </div>

  {% if not is_edit %}
  <label>수정 PIN (4자리)</label>
  <input name="pin" maxlength="4" required placeholder="예: 1234">
  <p class="small">※ 제출 후 수정 시 필요합니다. 본인만 보관하세요.</p>
  {% endif %}

  <div class="card">
    <h3>① 본인의 직무 정리</h3>
    <label>핵심 역할(1,000자 이내)</label>
    <textarea name="job_summary" required maxlength="1000"
      placeholder="내가 맡은 역할과 책임 범위를 요약하세요. (실제로 수행한 업무 기준)">{{ row['job_summary'] if row else '' }}</textarea>
  </div>

  <div class="card">
    <h3>② 업무성과 정리</h3>

    <label>업무성과 등급</label>
    <select name="self_perf_grade" required>
      <option value="">등급을 선택하세요</option>
      {% for g in grades %}
        <option value="{{ g }}" {% if row and row['self_perf_grade']==g %}selected{% endif %}>{{ grade_labels[g] }}</option>
      {% endfor %}
    </select>

    <label>주요 성과 및 판단근거(수치/사례 포함, 1000자 이내)</label>
    <textarea name="performance" required maxlength="1000"
      placeholder="주요 성과(결과)를 판단근거(수치/사례)와 함께 작성하세요.">{{ performance_combined }}</textarea>
  </div>

  <div class="card">
    <h3>③ 업무역량 정의</h3>

    <label>업무역량 등급</label>
    <select name="self_comp_grade" required>
      <option value="">등급을 선택하세요</option>
      {% for g in grades %}
        <option value="{{ g }}" {% if row and row['self_comp_grade']==g %}selected{% endif %}>{{ grade_labels[g] }}</option>
      {% endfor %}
    </select>

    <label>발휘한 역량 및 판단근거(사례 포함, 1000자 이내)</label>
    <textarea name="competency" required maxlength="1000"
      placeholder="발휘한 역량(행동)을 판단근거(사례)를 함께 작성하세요.">{{ competency_combined }}</textarea>
  </div>

  <button class="btn primary" type="submit">{{ '수정 저장' if is_edit else '제출' }}</button>
  <a class="btn" href="/">홈</a>
</form>
"""

DONE = """
{{ style|safe }}
<h1>완료</h1>
<p><b>{{ name }}</b>님의 평가가 저장되었습니다.</p>
<div class="card">
  <span class="small">사번: {{ employee_id }} · 최종수정: {{ when }}</span>
</div>
<div class="card">
  <a class="btn primary" href="/">홈</a>
</div>
"""

HR_LOGIN = """
{{ style|safe }}
<h1>HR 로그인</h1>
<p class="small">HR 전용 PIN을 입력하세요.</p>
{% if message %}<p class="warn">{{ message }}</p>{% endif %}

<form method="post">
  <label>HR PIN</label>
  <input name="pin" maxlength="10" required>
  <button class="btn primary" style="margin-top:10px;" type="submit">로그인</button>
  <a class="btn" href="/">홈</a>
</form>
"""

HR_VIEW = """
{{ style|safe }}
<h1>HR - 본인평가 제출 현황</h1>

<div class="card">
  <a class="btn" href="/hr/employees">직원/평가자 매핑 업로드</a>
  <a class="btn primary" href="/hr/export">본인평가 CSV</a>
  <a class="btn primary" href="/hr/eval_export">평가결과 CSV</a>
  <a class="btn" href="/hr/logout">로그아웃</a>
  <a class="btn" href="/">홈</a>
</div>

<div class="card">
  <h3>1/2차 평가 진행 현황</h3>
  {% if total_emp == 0 %}
    <p class="warn">직원 매핑이 없습니다. 먼저 직원/평가자 매핑 CSV를 업로드하세요.</p>
  {% else %}
    <div class="kpi">
      <div class="box">
        <b>평가 대상(직원 매핑)</b><br/>
        {{ total_emp }}명
      </div>
      <div class="box">
        <b>1차(파트장) 대상</b><br/>
        {{ l1_done }} / {{ l1_required }} ({{ l1_rate }})
        <div class="small">※ 파트가 있는 직원만 대상</div>
      </div>
      <div class="box">
        <b>2차(팀장) 대상</b><br/>
        {{ l2_done }} / {{ l2_required }} ({{ l2_rate }})
        <div class="small">※ 전체 직원 대상</div>
      </div>
    </div>
  {% endif %}
</div>

<div class="card">
  <h3>최종등급 분포(2차 기준)</h3>
  <div class="kpi">
    <div class="box"><b>S</b><br/>{{ dist['S'] }}명</div>
    <div class="box"><b>A</b><br/>{{ dist['A'] }}명</div>
    <div class="box"><b>B</b><br/>{{ dist['B'] }}명</div>
    <div class="box"><b>C</b><br/>{{ dist['C'] }}명</div>
    <div class="box"><b>D</b><br/>{{ dist['D'] }}명</div>
    <div class="box"><b>미평가</b><br/>{{ dist['미평가'] }}명</div>
  </div>
</div>

<div class="card">
  <h3>제출된 본인평가 목록(최신순)</h3>
  {% if rows|length == 0 %}
    <div class="small">아직 제출된 본인평가가 없습니다.</div>
  {% endif %}

  {% for r in rows %}
    <div style="margin-top:10px;">
      <b>{{ r['name'] }}</b> ({{ r['position'] }} / {{ r['employee_id'] }}) · {{ r['department'] }}
      <span class="small"> · 최종수정 {{ r['updated_at'] }}</span>
    </div>
  {% endfor %}
</div>
"""

HR_EMP_UPLOAD = """
{{ style|safe }}
<h1>HR - 직원/평가자 매핑 업로드</h1>
<p class="small">
employees.csv 업로드<br/>
컬럼: employee_id,name,team,part,part_lead_id,part_lead_pin,team_lead_id,team_lead_pin
</p>
{% if message %}<p class="warn">{{ message }}</p>{% endif %}

<div class="card">
  <a class="btn" href="/hr">HR 현황</a>
  <a class="btn" href="/hr/logout">로그아웃</a>
</div>

<form method="post" enctype="multipart/form-data">
  <label>CSV 파일 선택</label>
  <input type="file" name="file" accept=".csv" required>
  <button class="btn primary" style="margin-top:10px;" type="submit">업로드</button>
</form>
"""

REVIEWER_LOGIN = """
{{ style|safe }}
<h1>평가자 로그인</h1>
<p class="small">평가자 사번 + 본인 PIN(개별)을 입력하세요.</p>
{% if message %}<p class="warn">{{ message }}</p>{% endif %}

<form method="post">
  <label>평가자 사번</label>
  <input name="reviewer_id" required placeholder="예: 26A80001">
  <label>평가자 PIN</label>
  <input name="pin" maxlength="10" required placeholder="예: 2468">
  <button class="btn primary" style="margin-top:10px;" type="submit">로그인</button>
  <a class="btn" href="/">홈</a>
</form>
"""

REVIEWER_DASH = """
{{ style|safe }}
<h1>평가자 대시보드</h1>
<p class="small">로그인 사번: <b>{{ reviewer_id }}</b></p>

<div class="card">
  <a class="btn" href="/reviewer/logout">로그아웃</a>
  <a class="btn" href="/">홈</a>
</div>

<div class="card">
  <h3>1차 평가 대상 (파트장)</h3>
  {% if l1|length == 0 %}<p class="small">대상이 없습니다.</p>{% endif %}
  {% for r in l1 %}
    <div style="margin-top:8px;">
      <b>{{ r['name'] }}</b> ({{ r['employee_id'] }}) · {{ r['team'] }} / {{ r['part'] }}
      <a class="btn primary" style="margin-left:10px;" href="/reviewer/l1/{{ r['employee_id'] }}">1차 평가</a>
      <span class="small"> ({{ '완료' if r['done']==1 else '미작성' }})</span>
    </div>
  {% endfor %}
</div>

<div class="card">
  <h3>2차 평가 대상 (팀장)</h3>
  {% if l2|length == 0 %}<p class="small">대상이 없습니다.</p>{% endif %}
  {% for r in l2 %}
    <div style="margin-top:8px;">
      <b>{{ r['name'] }}</b> ({{ r['employee_id'] }}) · {{ r['team'] }}{% if r['part'] %} / {{ r['part'] }}{% endif %}
      <a class="btn primary" style="margin-left:10px;" href="/reviewer/l2/{{ r['employee_id'] }}">2차 평가</a>
      <span class="small">(1차: {{ '완료' if r['l1_done']==1 else '없음/미작성' }}, 2차: {{ '완료' if r['l2_done']==1 else '미작성' }})</span>
    </div>
  {% endfor %}
</div>
"""

REVIEW_FORM = """
{{ style|safe }}
<h1>{{ stage }}차 평가</h1>

<p style="font-size:16px; font-weight:600; margin-top:6px;">
  대상: {{ emp['name'] }} ({{ emp['employee_id'] }}) · {{ emp['team'] }}{% if emp['part'] %} / {{ emp['part'] }}{% endif %}
</p>

<div class="card">
  <h3>본인평가 요약</h3>

  <div style="font-size:16px; font-weight:700; margin-top:8px;">직무정리</div>
  <div class="card textbox" style="margin-top:6px;">{{ selfr['job_summary'] }}</div>

  <div style="font-size:16px; font-weight:700; margin-top:12px;">
    업무성과 등급: {{ self_perf_label }}
  </div>
  <div style="font-size:16px; font-weight:700; margin-top:6px;">주요 성과 및 판단근거</div>
  <div class="card textbox" style="margin-top:6px;">{{ self_perf_text }}</div>

  <div style="font-size:16px; font-weight:700; margin-top:12px;">
    업무역량 등급: {{ self_comp_label }}
  </div>
  <div style="font-size:16px; font-weight:700; margin-top:6px;">발휘한 역량 및 판단근거</div>
  <div class="card textbox" style="margin-top:6px;">{{ self_comp_text }}</div>
</div>

{% if l1 and stage == '2' %}
<div class="card">
  <h3>1차 평가(파트장) 참고</h3>

  <div style="font-size:16px; font-weight:700; margin-top:6px;">
    성과등급: {{ l1['perf_grade'] }} / 역량등급: {{ l1['comp_grade'] }}
  </div>
  <div style="font-size:16px; font-weight:700; margin-top:6px;">
    최종등급: {{ l1['final_grade'] }}
  </div>

  <div style="font-size:16px; font-weight:700; margin-top:10px;">최종등급 근거</div>
  <div class="card textbox" style="margin-top:6px;">{{ l1['final_reason'] }}</div>
</div>
{% endif %}

{% if message %}<p class="warn">{{ message }}</p>{% endif %}

<form method="post">
  <div class="row">
    <div>
      <label>업무성과 등급</label>
      <select name="perf_grade" required>
        {% for g in grades %}
          <option value="{{ g }}" {% if cur and cur['perf_grade']==g %}selected{% endif %}>{{ grade_labels[g] }}</option>
        {% endfor %}
      </select>
    </div>
    <div>
      <label>직무역량 등급</label>
      <select name="comp_grade" required>
        {% for g in grades %}
          <option value="{{ g }}" {% if cur and cur['comp_grade']==g %}selected{% endif %}>{{ grade_labels[g] }}</option>
        {% endfor %}
      </select>
    </div>
  </div>

  <div class="card">
    <h3>최종등급</h3>
    <p class="small">※ 업무성과 등급과 직무역량 등급을 종합하여 최종등급을 부여합니다.</p>

    <label>최종등급</label>
    <select name="final_grade" required>
      {% for g in grades %}
        <option value="{{ g }}" {% if cur and cur['final_grade']==g %}selected{% endif %}>{{ grade_labels[g] }}</option>
      {% endfor %}
    </select>

    <label>최종등급 판단근거 (500자 이내)</label>
    <textarea name="final_reason" required maxlength="500"
      placeholder="성과/역량을 종합하여 최종등급을 부여한 이유를 500자 이내로 작성하세요.">{{ cur['final_reason'] if cur else '' }}</textarea>
  </div>

  <button class="btn primary" type="submit">저장</button>
  <a class="btn" href="/reviewer">목록</a>
</form>
"""

# --------------------
# ROUTES (직원)
# --------------------
@app.route("/")
def home():
    return render_template_string(HOME, style=STYLE)


@app.route("/self", methods=["GET", "POST"])
def self_form():
    if request.method == "POST":
        employee_id = request.form["employee_id"].strip()
        pin = request.form["pin"].strip()

        if len(pin) != 4 or not pin.isdigit():
            return render_template_string(
                FORM, style=STYLE, title="본인평가 작성",
                row=None, employee_id=employee_id, departments=DEPARTMENTS,
                is_edit=False, message="PIN은 숫자 4자리로 입력해주세요.",
                grades=GRADES, grade_labels=GRADE_LABELS,
                performance_combined=request.form.get("performance", "").strip(),
                competency_combined=request.form.get("competency", "").strip(),
            )

        conn = db()
        exists = conn.execute("SELECT employee_id FROM self_reviews WHERE employee_id=?", (employee_id,)).fetchone()
        if exists:
            conn.close()
            return render_template_string(
                FORM, style=STYLE, title="본인평가 작성",
                row=None, employee_id=employee_id, departments=DEPARTMENTS,
                is_edit=False,
                message="이미 제출된 사번입니다. 홈에서 '본인평가 수정'으로 들어가 PIN 인증 후 수정하세요.",
                grades=GRADES, grade_labels=GRADE_LABELS,
                performance_combined=request.form.get("performance", "").strip(),
                competency_combined=request.form.get("competency", "").strip(),
            )

        now = datetime.now().isoformat(timespec="seconds")

        conn.execute("""
            INSERT INTO self_reviews (
                employee_id, pin_hash, created_at, updated_at,
                name, position, department,
                job_summary,
                performance, performance_evidence,
                competency, competency_evidence,
                self_perf_grade, self_comp_grade
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            employee_id,
            hash_pin(pin),
            now, now,
            request.form["name"].strip(),
            request.form["position"].strip(),
            request.form["department"].strip(),
            request.form["job_summary"].strip(),
            request.form["performance"].strip(),
            "",  # 신규 입력에서는 사용 안 함
            request.form["competency"].strip(),
            "",  # 신규 입력에서는 사용 안 함
            request.form["self_perf_grade"],
            request.form["self_comp_grade"],
        ))
        conn.commit()
        conn.close()

        return render_template_string(DONE, style=STYLE, name=request.form["name"], employee_id=employee_id, when=now)

    return render_template_string(
        FORM, style=STYLE, title="본인평가 작성",
        row=None, employee_id="", departments=DEPARTMENTS,
        is_edit=False, message="",
        grades=GRADES, grade_labels=GRADE_LABELS,
        performance_combined="", competency_combined=""
    )


@app.route("/verify", methods=["POST"])
def verify():
    employee_id = request.form["employee_id"].strip()
    pin = request.form["pin"].strip()

    conn = db()
    row = conn.execute("SELECT employee_id, pin_hash FROM self_reviews WHERE employee_id=?", (employee_id,)).fetchone()
    conn.close()

    if not row or row["pin_hash"] != hash_pin(pin):
        return render_template_string(HOME, style=STYLE)

    return redirect(url_for("edit", employee_id=employee_id))


@app.route("/edit/<employee_id>", methods=["GET", "POST"])
def edit(employee_id):
    employee_id = employee_id.strip()
    conn = db()
    row = conn.execute("SELECT * FROM self_reviews WHERE employee_id=?", (employee_id,)).fetchone()

    if not row:
        conn.close()
        return redirect(url_for("home"))

    if request.method == "POST":
        now = datetime.now().isoformat(timespec="seconds")

        conn.execute("""
            UPDATE self_reviews SET
              updated_at=?, name=?, position=?, department=?,
              job_summary=?,
              performance=?,
              competency=?,
              self_perf_grade=?,
              self_comp_grade=?
            WHERE employee_id=?
        """, (
            now,
            request.form["name"].strip(),
            request.form["position"].strip(),
            request.form["department"].strip(),
            request.form["job_summary"].strip(),
            request.form["performance"].strip(),
            request.form["competency"].strip(),
            request.form["self_perf_grade"],
            request.form["self_comp_grade"],
            employee_id
        ))
        conn.commit()
        conn.close()
        return render_template_string(DONE, style=STYLE, name=request.form["name"], employee_id=employee_id, when=now)

    performance_combined = build_combined_text(rv(row, "performance"), rv(row, "performance_evidence"))
    competency_combined = build_combined_text(rv(row, "competency"), rv(row, "competency_evidence"))

    conn.close()
    return render_template_string(
        FORM, style=STYLE, title="본인평가 수정",
        row=row, employee_id=employee_id, departments=DEPARTMENTS,
        is_edit=True, message="",
        grades=GRADES, grade_labels=GRADE_LABELS,
        performance_combined=performance_combined, competency_combined=competency_combined
    )

# --------------------
# HR
# --------------------
@app.route("/hr/login", methods=["GET", "POST"])
def hr_login():
    if request.method == "POST":
        if request.form.get("pin", "").strip() == HR_PIN:
            session["hr_authed"] = True
            return redirect(url_for("hr"))
        return render_template_string(HR_LOGIN, style=STYLE, message="PIN이 올바르지 않습니다.")
    return render_template_string(HR_LOGIN, style=STYLE, message="")


@app.route("/hr/logout")
def hr_logout():
    session.pop("hr_authed", None)
    return redirect(url_for("home"))


@app.route("/hr")
def hr():
    guard = require_hr()
    if guard:
        return guard

    summary = compute_hr_summary()

    conn = db()
    rows = conn.execute("""
        SELECT employee_id, name, position, department, created_at, updated_at
        FROM self_reviews
        ORDER BY updated_at DESC
    """).fetchall()
    conn.close()

    return render_template_string(
        HR_VIEW,
        style=STYLE,
        rows=rows,
        total_emp=summary["total_emp"],
        l1_required=summary["l1_required"],
        l1_done=summary["l1_done"],
        l1_rate=summary["l1_rate"],
        l2_required=summary["l2_required"],
        l2_done=summary["l2_done"],
        l2_rate=summary["l2_rate"],
        dist=summary["dist"]
    )


@app.route("/hr/employees", methods=["GET", "POST"])
def hr_employees():
    guard = require_hr()
    if guard:
        return guard

    if request.method == "POST":
        f = request.files.get("file")
        if not f:
            return render_template_string(HR_EMP_UPLOAD, style=STYLE, message="파일이 없습니다.")

        try:
            content = f.stream.read().decode("utf-8-sig").splitlines()
            reader = csv.DictReader(content)

            required_cols = [
                "employee_id", "name", "team", "part",
                "part_lead_id", "part_lead_pin",
                "team_lead_id", "team_lead_pin"
            ]
            for c in required_cols:
                if c not in reader.fieldnames:
                    return render_template_string(HR_EMP_UPLOAD, style=STYLE, message=f"컬럼 누락: {c}")

            conn = db()
            conn.execute("DELETE FROM employees")
            conn.execute("DELETE FROM reviewers")

            seen = set()

            for row in reader:
                emp_id = (row.get("employee_id") or "").strip()
                name = (row.get("name") or "").strip()
                team = (row.get("team") or "").strip()
                part = (row.get("part", "") or "").strip() or None

                part_lead_id = (row.get("part_lead_id", "") or "").strip() or None
                team_lead_id = (row.get("team_lead_id") or "").strip()

                part_lead_pin = (row.get("part_lead_pin", "") or "").strip() or None
                team_lead_pin = (row.get("team_lead_pin", "") or "").strip() or None

                if not emp_id or not name or not team or not team_lead_id:
                    continue

                conn.execute("""
                    INSERT INTO employees (employee_id, name, team, part, part_lead_id, team_lead_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (emp_id, name, team, part, part_lead_id, team_lead_id))

                if part_lead_id and part_lead_pin:
                    if part_lead_id not in seen:
                        conn.execute(
                            "INSERT INTO reviewers (reviewer_id, pin_hash) VALUES (?, ?)",
                            (part_lead_id, hash_pin(part_lead_pin))
                        )
                        seen.add(part_lead_id)

                if team_lead_id and team_lead_pin:
                    if team_lead_id not in seen:
                        conn.execute(
                            "INSERT INTO reviewers (reviewer_id, pin_hash) VALUES (?, ?)",
                            (team_lead_id, hash_pin(team_lead_pin))
                        )
                        seen.add(team_lead_id)

            conn.commit()
            conn.close()
            return render_template_string(HR_EMP_UPLOAD, style=STYLE, message="업로드 완료! (평가자 개별 PIN 등록 완료)")

        except Exception as e:
            return render_template_string(HR_EMP_UPLOAD, style=STYLE, message=f"업로드 실패: {e}")

    return render_template_string(HR_EMP_UPLOAD, style=STYLE, message="")

# 본인평가 CSV (csv.writer로 안전하게 생성 / 제출자 전원 = self_reviews 기준)
@app.route("/hr/export")
def hr_export():
    guard = require_hr()
    if guard:
        return guard

    conn = db()
    rows = conn.execute("""
        SELECT
            employee_id AS emp_id,
            name AS name,
            position AS position,
            department AS department,
            created_at AS created_at,
            updated_at AS updated_at,
            job_summary AS job_summary,
            COALESCE(self_perf_grade,'') AS self_perf_grade,
            performance AS performance,
            performance_evidence AS performance_evidence,
            COALESCE(self_comp_grade,'') AS self_comp_grade,
            competency AS competency,
            competency_evidence AS competency_evidence
        FROM self_reviews
        ORDER BY updated_at DESC
    """).fetchall()
    conn.close()

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)

    writer.writerow([
        "사번",
        "이름",
        "직급",
        "부서",
        "최초작성일",
        "최종수정일",
        "직무정리",
        "업무성과 등급",
        "주요 성과 및 판단근거",
        "업무역량 등급",
        "발휘한 역량 및 판단근거",
    ])

    for r in rows:
        perf_combined = build_combined_text(rv(r, "performance"), rv(r, "performance_evidence"))
        comp_combined = build_combined_text(rv(r, "competency"), rv(r, "competency_evidence"))

        writer.writerow([
            rv(r, "emp_id"),
            rv(r, "name"),
            rv(r, "position"),
            rv(r, "department"),
            rv(r, "created_at"),
            rv(r, "updated_at"),
            rv(r, "job_summary"),
            label_grade(rv(r, "self_perf_grade")),
            perf_combined,
            label_grade(rv(r, "self_comp_grade")),
            comp_combined,
        ])

    csv_text = output.getvalue()
    csv_bytes = ("\ufeff" + csv_text).encode("utf-8")
    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=hr_self_reviews.csv"}
    )

# 평가결과 CSV (csv.writer로 안전하게 생성)
@app.route("/hr/eval_export")
def hr_eval_export():
    guard = require_hr()
    if guard:
        return guard

    conn = db()
    rows = conn.execute("""
        SELECT
          e.employee_id AS emp_id,
          e.name AS emp_name,
          e.team AS team,
          COALESCE(e.part,'') AS part,
          COALESCE(e.part_lead_id,'') AS part_lead_id,
          COALESCE(e.team_lead_id,'') AS team_lead_id,

          COALESCE(s.position,'') AS position,
          COALESCE(s.department,'') AS department,
          COALESCE(s.updated_at,'') AS self_updated_at,

          COALESCE(l1.reviewer_id,'') AS l1_reviewer,
          COALESCE(l1.updated_at,'') AS l1_updated_at,
          COALESCE(l1.perf_grade,'') AS l1_perf,
          COALESCE(l1.comp_grade,'') AS l1_comp,
          COALESCE(l1.final_grade,'') AS l1_final,
          COALESCE(l1.final_reason,'') AS l1_reason,

          COALESCE(l2.reviewer_id,'') AS l2_reviewer,
          COALESCE(l2.updated_at,'') AS l2_updated_at,
          COALESCE(l2.perf_grade,'') AS l2_perf,
          COALESCE(l2.comp_grade,'') AS l2_comp,
          COALESCE(l2.final_grade,'') AS l2_final,
          COALESCE(l2.final_reason,'') AS l2_reason

        FROM employees e
        LEFT JOIN self_reviews s ON e.employee_id = s.employee_id
        LEFT JOIN reviews_l1 l1 ON e.employee_id = l1.employee_id
        LEFT JOIN reviews_l2 l2 ON e.employee_id = l2.employee_id
        ORDER BY e.team, e.part, e.name
    """).fetchall()
    conn.close()

    header = [
        "사번","이름","직급","부서","팀","파트",
        "파트장사번","팀장사번","본인평가최종수정",
        "1차평가자","1차최종수정","1차성과등급","1차역량등급","1차최종등급","1차최종근거",
        "2차평가자","2차최종수정","2차성과등급","2차역량등급","2차최종등급","2차최종근거"
    ]

    output = io.StringIO()
    writer = csv.writer(output, quoting=csv.QUOTE_MINIMAL)
    writer.writerow(header)

    for r in rows:
        writer.writerow([
            rv(r, "emp_id"),
            rv(r, "emp_name"),
            rv(r, "position"),
            rv(r, "department"),
            rv(r, "team"),
            rv(r, "part"),
            rv(r, "part_lead_id"),
            rv(r, "team_lead_id"),
            rv(r, "self_updated_at"),
            rv(r, "l1_reviewer"),
            rv(r, "l1_updated_at"),
            rv(r, "l1_perf"),
            rv(r, "l1_comp"),
            rv(r, "l1_final"),
            rv(r, "l1_reason"),
            rv(r, "l2_reviewer"),
            rv(r, "l2_updated_at"),
            rv(r, "l2_perf"),
            rv(r, "l2_comp"),
            rv(r, "l2_final"),
            rv(r, "l2_reason"),
        ])

    csv_text = output.getvalue()
    csv_bytes = ("\ufeff" + csv_text).encode("utf-8")
    return Response(
        csv_bytes,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=hr_eval_results.csv"}
    )

# --------------------
# 평가자(파트장/팀장) 로그인/대시보드/평가
# --------------------
@app.route("/reviewer/login", methods=["GET", "POST"])
def reviewer_login():
    if request.method == "POST":
        reviewer_id = request.form.get("reviewer_id", "").strip()
        pin = request.form.get("pin", "").strip()

        conn = db()
        rr = conn.execute("SELECT * FROM reviewers WHERE reviewer_id=?", (reviewer_id,)).fetchone()
        conn.close()

        if not rr or rv(rr, "pin_hash") != hash_pin(pin):
            return render_template_string(REVIEWER_LOGIN, style=STYLE,
                                          message="사번 또는 PIN이 올바르지 않습니다. (HR 매핑 업로드를 먼저 확인하세요)")

        session["reviewer_authed"] = True
        session["reviewer_id"] = reviewer_id
        return redirect(url_for("reviewer_dash"))

    return render_template_string(REVIEWER_LOGIN, style=STYLE, message="")


@app.route("/reviewer/logout")
def reviewer_logout():
    session.pop("reviewer_authed", None)
    session.pop("reviewer_id", None)
    return redirect(url_for("home"))


@app.route("/reviewer")
def reviewer_dash():
    guard = require_reviewer()
    if guard:
        return guard

    reviewer_id = session["reviewer_id"]
    conn = db()

    l1 = conn.execute("""
        SELECT e.employee_id, e.name, e.team, COALESCE(e.part,'') as part,
               CASE WHEN r.employee_id IS NULL THEN 0 ELSE 1 END as done
        FROM employees e
        LEFT JOIN reviews_l1 r ON e.employee_id = r.employee_id
        WHERE e.part IS NOT NULL AND e.part_lead_id = ?
        ORDER BY e.team, e.part, e.name
    """, (reviewer_id,)).fetchall()

    l2 = conn.execute("""
        SELECT e.employee_id, e.name, e.team, COALESCE(e.part,'') as part,
               CASE WHEN r1.employee_id IS NULL THEN 0 ELSE 1 END as l1_done,
               CASE WHEN r2.employee_id IS NULL THEN 0 ELSE 1 END as l2_done
        FROM employees e
        LEFT JOIN reviews_l1 r1 ON e.employee_id = r1.employee_id
        LEFT JOIN reviews_l2 r2 ON e.employee_id = r2.employee_id
        WHERE e.team_lead_id = ?
        ORDER BY e.team, e.part, e.name
    """, (reviewer_id,)).fetchall()

    conn.close()
    return render_template_string(REVIEWER_DASH, style=STYLE, reviewer_id=reviewer_id, l1=l1, l2=l2)


def load_emp_and_self(employee_id):
    conn = db()
    emp = conn.execute("SELECT * FROM employees WHERE employee_id=?", (employee_id,)).fetchone()
    selfr = conn.execute("SELECT * FROM self_reviews WHERE employee_id=?", (employee_id,)).fetchone()
    conn.close()
    return emp, selfr


@app.route("/reviewer/l1/<employee_id>", methods=["GET", "POST"])
def reviewer_l1(employee_id):
    guard = require_reviewer()
    if guard:
        return guard

    reviewer_id = session["reviewer_id"]
    employee_id = employee_id.strip()

    emp, selfr = load_emp_and_self(employee_id)
    if not emp or not selfr:
        return redirect(url_for("reviewer_dash"))

    if not rv(emp, "part") or rv(emp, "part_lead_id") != reviewer_id:
        return redirect(url_for("reviewer_dash"))

    self_perf_text = build_combined_text(rv(selfr, "performance"), rv(selfr, "performance_evidence"))
    self_comp_text = build_combined_text(rv(selfr, "competency"), rv(selfr, "competency_evidence"))
    self_perf_label = label_grade(rv(selfr, "self_perf_grade"))
    self_comp_label = label_grade(rv(selfr, "self_comp_grade"))

    conn = db()
    cur = conn.execute("SELECT * FROM reviews_l1 WHERE employee_id=?", (employee_id,)).fetchone()

    if request.method == "POST":
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute("""
            INSERT INTO reviews_l1 (
                employee_id, created_at, updated_at, reviewer_id,
                perf_grade, comp_grade, final_grade, final_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(employee_id) DO UPDATE SET
                updated_at=excluded.updated_at,
                reviewer_id=excluded.reviewer_id,
                perf_grade=excluded.perf_grade,
                comp_grade=excluded.comp_grade,
                final_grade=excluded.final_grade,
                final_reason=excluded.final_reason
        """, (
            employee_id, now, now, reviewer_id,
            request.form["perf_grade"],
            request.form["comp_grade"],
            request.form["final_grade"],
            request.form["final_reason"].strip()
        ))
        conn.commit()
        cur = conn.execute("SELECT * FROM reviews_l1 WHERE employee_id=?", (employee_id,)).fetchone()
        conn.close()
        return render_template_string(
            REVIEW_FORM, style=STYLE, stage="1",
            emp=emp, selfr=selfr, l1=None, cur=cur,
            grades=GRADES, grade_labels=GRADE_LABELS,
            self_perf_text=self_perf_text, self_comp_text=self_comp_text,
            self_perf_label=self_perf_label, self_comp_label=self_comp_label,
            message="저장 완료"
        )

    conn.close()
    return render_template_string(
        REVIEW_FORM, style=STYLE, stage="1",
        emp=emp, selfr=selfr, l1=None, cur=cur,
        grades=GRADES, grade_labels=GRADE_LABELS,
        self_perf_text=self_perf_text, self_comp_text=self_comp_text,
        self_perf_label=self_perf_label, self_comp_label=self_comp_label,
        message=""
    )


@app.route("/reviewer/l2/<employee_id>", methods=["GET", "POST"])
def reviewer_l2(employee_id):
    guard = require_reviewer()
    if guard:
        return guard

    reviewer_id = session["reviewer_id"]
    employee_id = employee_id.strip()

    emp, selfr = load_emp_and_self(employee_id)
    if not emp or not selfr:
        return redirect(url_for("reviewer_dash"))

    if rv(emp, "team_lead_id") != reviewer_id:
        return redirect(url_for("reviewer_dash"))

    self_perf_text = build_combined_text(rv(selfr, "performance"), rv(selfr, "performance_evidence"))
    self_comp_text = build_combined_text(rv(selfr, "competency"), rv(selfr, "competency_evidence"))
    self_perf_label = label_grade(rv(selfr, "self_perf_grade"))
    self_comp_label = label_grade(rv(selfr, "self_comp_grade"))

    conn = db()
    l1 = conn.execute("SELECT * FROM reviews_l1 WHERE employee_id=?", (employee_id,)).fetchone()
    cur = conn.execute("SELECT * FROM reviews_l2 WHERE employee_id=?", (employee_id,)).fetchone()

    if request.method == "POST":
        now = datetime.now().isoformat(timespec="seconds")
        conn.execute("""
            INSERT INTO reviews_l2 (
                employee_id, created_at, updated_at, reviewer_id,
                perf_grade, comp_grade, final_grade, final_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(employee_id) DO UPDATE SET
                updated_at=excluded.updated_at,
                reviewer_id=excluded.reviewer_id,
                perf_grade=excluded.perf_grade,
                comp_grade=excluded.comp_grade,
                final_grade=excluded.final_grade,
                final_reason=excluded.final_reason
        """, (
            employee_id, now, now, reviewer_id,
            request.form["perf_grade"],
            request.form["comp_grade"],
            request.form["final_grade"],
            request.form["final_reason"].strip()
        ))
        conn.commit()
        cur = conn.execute("SELECT * FROM reviews_l2 WHERE employee_id=?", (employee_id,)).fetchone()
        conn.close()
        return render_template_string(
            REVIEW_FORM, style=STYLE, stage="2",
            emp=emp, selfr=selfr, l1=l1, cur=cur,
            grades=GRADES, grade_labels=GRADE_LABELS,
            self_perf_text=self_perf_text, self_comp_text=self_comp_text,
            self_perf_label=self_perf_label, self_comp_label=self_comp_label,
            message="저장 완료"
        )

    conn.close()
    return render_template_string(
        REVIEW_FORM, style=STYLE, stage="2",
        emp=emp, selfr=selfr, l1=l1, cur=cur,
        grades=GRADES, grade_labels=GRADE_LABELS,
        self_perf_text=self_perf_text, self_comp_text=self_comp_text,
        self_perf_label=self_perf_label, self_comp_label=self_comp_label,
        message=""
    )


# --------------------
# RUN (로컬 실행용)
# --------------------
if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8080)
