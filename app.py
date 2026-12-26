import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import gspread
from google.oauth2.service_account import Credentials
import re
import time
import random
import io
import base64
from datetime import datetime
import pytz

# ================= 基本設定與版本號 =================
APP_VERSION = "multilingual-lite v1.10 (2026-12-26)"

st.set_page_config(
    page_title="多語英文聽力填空測驗系統",
    page_icon="🎧",
    layout="centered",
    initial_sidebar_state="collapsed"
)

TZ = pytz.timezone('Asia/Taipei')
# 若要改用獨立試算表，請在此換成新的 SPREADSHEET_ID（或於 Streamlit Secrets 設定 MULTILINGUAL_SPREADSHEET_ID）
DEFAULT_SPREADSHEET_ID = "1dtHgGX83k91_9dB4VS_qa7BoqJyN2ajmzAdDu0uKBiA"
SPREADSHEET_ID = str(st.secrets.get("MULTILINGUAL_SPREADSHEET_ID", DEFAULT_SPREADSHEET_ID)).strip()

st.markdown("""
    <style>
    #MainMenu {visibility: hidden;}
    footer {visibility: hidden;}
    .stDeployButton {display:none;}
    .ver-badge {
        color: #888;
        font-size: 12px;
        text-align: right;
        margin-top: -10px;
        margin-bottom: 8px;
    }
    </style>
""", unsafe_allow_html=True)

# ================= 輔助函式：Google Drive 音檔與圖片 =================
def extract_gdrive_file_id(url: str) -> str:
    url = str(url).strip()
    if not url:
        return ""
    m = re.search(r"/file/d/([a-zA-Z0-9_-]+)", url)
    if m:
        return m.group(1)
    m2 = re.search(r"[?&]id=([a-zA-Z0-9_-]+)", url)
    if m2 and "drive.google.com" in url:
        return m2.group(1)
    return ""

def normalize_gdrive_url(url: str, mode="download") -> str:
    url = str(url).strip()
    if not url:
        return ""
    file_id = extract_gdrive_file_id(url)
    if file_id:
        if mode == "image":
            return f"https://drive.google.com/thumbnail?id={file_id}&sz=w1000"
        return f"https://drive.google.com/uc?export=download&id={file_id}"
    return url

def is_audio_link(text: str) -> bool:
    t = str(text).strip().lower()
    if not t.startswith("http"):
        return False
    return any(ext in t for ext in [".mp3", ".m4a", ".wav", ".ogg", ".aac"]) or "drive.google.com" in t

@st.cache_data(ttl=3600, show_spinner=False)
def fetch_gdrive_audio_bytes(url: str):
    url = str(url).strip()
    file_id = extract_gdrive_file_id(url)
    if not file_id:
        return None, "非 Google Drive 連結"

    api_err = ""
    try:
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseDownload

        creds_dict = dict(st.secrets["gcp_service_account"])
        scopes = ["https://www.googleapis.com/auth/drive.readonly"]
        creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
        drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
        request = drive_service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        data = buf.getvalue()
        if len(data) > 100:
            return data, "OK (Drive API)"
    except Exception as e_api:
        api_err = str(e_api)

    try:
        import requests
        sess = requests.Session()
        dl_url = f"https://drive.google.com/uc?export=download&id={file_id}"
        resp = sess.get(dl_url, timeout=20)
        if "confirm=" in resp.text or "virus scan warning" in resp.text.lower():
            m = re.search(r'confirm=([0-9A-Za-z_-]+)', resp.text)
            if m:
                resp = sess.get(f"https://drive.google.com/uc?export=download&confirm={m.group(1)}&id={file_id}", timeout=20)
        ctype = resp.headers.get("Content-Type", "").lower()
        if resp.status_code == 200 and "text/html" not in ctype and len(resp.content) > 100:
            return resp.content, "OK (Direct)"
        return None, f"Drive API 失敗: {api_err} | HTTP {resp.status_code} ({ctype})"
    except Exception as e_req:
        return None, f"Drive API 失敗: {api_err} | 備援失敗: {e_req}"

def render_sound_test_widget():
    html = """
    <div style="
        background:#eef6ff; border:1px solid #b6d4fe; border-radius:10px;
        padding:10px 14px; margin-bottom:4px; box-sizing:border-box;
        display:flex; align-items:center; flex-wrap:wrap; gap:10px;
        font-family:-apple-system,BlinkMacSystemFont,'Microsoft JhengHei',sans-serif;">
        <button id="test-sound-btn" type="button" style="
            background:#0d6efd; color:#fff; border:none; border-radius:8px;
            padding:8px 14px; font-size:14px; font-weight:bold; cursor:pointer;
            white-space:nowrap;">
            🎧 播放測試音效
        </button>
        <div style="display:flex; align-items:center; gap:8px; flex:1; min-width:170px;">
            <span style="font-size:14px; color:#084298; font-weight:bold; white-space:nowrap;">🔊 音量</span>
            <input id="test-vol-slider" type="range" min="0" max="1" step="0.05" value="0.8" style="flex:1; cursor:pointer;">
            <span id="test-vol-val" style="font-size:13px; color:#084298; font-weight:bold; width:38px; text-align:right;">80%</span>
        </div>
        <span id="test-sound-status" style="font-size:12px; color:#495057;">請確認耳機有聲音再開始作答</span>
    </div>
    <script>
    (function() {
        const parentWin = window.parent;
        if (parentWin._examVolume === undefined) parentWin._examVolume = 0.8;
        const btn = document.getElementById("test-sound-btn");
        const slider = document.getElementById("test-vol-slider");
        const valText = document.getElementById("test-vol-val");
        const status = document.getElementById("test-sound-status");
        slider.value = parentWin._examVolume;
        valText.innerText = Math.round(parentWin._examVolume * 100) + "%";
        slider.addEventListener("input", () => {
            const v = parseFloat(slider.value);
            parentWin._examVolume = v;
            valText.innerText = Math.round(v * 100) + "%";
        });
        btn.addEventListener("click", () => {
            try {
                const AudioCtx = window.AudioContext || window.webkitAudioContext;
                const ctx = new AudioCtx();
                const vol = parseFloat(slider.value);
                const now = ctx.currentTime;
                [523.25, 659.25, 783.99].forEach((freq, i) => {
                    const osc = ctx.createOscillator();
                    const gain = ctx.createGain();
                    osc.type = "sine";
                    osc.frequency.setValueAtTime(freq, now + i * 0.22);
                    gain.gain.setValueAtTime(0.001, now + i * 0.22);
                    gain.gain.linearRampToValueAtTime(Math.max(0.001, vol * 0.35), now + i * 0.22 + 0.03);
                    gain.gain.exponentialRampToValueAtTime(0.001, now + i * 0.22 + 0.2);
                    osc.connect(gain);
                    gain.connect(ctx.destination);
                    osc.start(now + i * 0.22);
                    osc.stop(now + i * 0.22 + 0.22);
                });
                status.innerText = "✅ 已播放測試音！";
                status.style.color = "#198754";
            } catch (e) {
                status.innerText = "⚠️ 無法播放測試音，請檢查裝置設定";
                status.style.color = "#b02a37";
            }
        });
    })();
    </script>
    """
    components.html(html, height=130, scrolling=True)

def render_audio_player(audio_url: str, player_id: str = "lite_main_audio"):
    audio_bytes, fetch_status = fetch_gdrive_audio_bytes(audio_url)
    if audio_bytes:
        b64_audio = base64.b64encode(audio_bytes).decode("utf-8")
        lower_u = str(audio_url).lower()
        if ".m4a" in lower_u or ".aac" in lower_u:
            mime = "audio/mp4"
        elif ".wav" in lower_u:
            mime = "audio/wav"
        elif ".ogg" in lower_u:
            mime = "audio/ogg"
        else:
            mime = "audio/mpeg"
        audio_src = f"data:{mime};base64,{b64_audio}"
        fallback_note = ""
    else:
        audio_src = normalize_gdrive_url(audio_url, mode="download")
        fallback_note = f"<div style='font-size:12px;color:#b02a37;margin-top:6px;'>⚠️ 音檔預載提示：{fetch_status}</div>"

    html = f"""
    <div style="
        background:#f0f4f8; border:1px solid #cbd5e1; border-radius:10px;
        padding:12px 14px; margin-bottom:4px; box-sizing:border-box;
        font-family:-apple-system,BlinkMacSystemFont,'Microsoft JhengHei',sans-serif;">
        <div style="font-size:13px; color:#334155; font-weight:bold; margin-bottom:8px;">
            🎧 聽力音檔（可自由暫停、拖曳回放、不限次數）
        </div>
        <audio id="aud-{player_id}" controls preload="auto" src="{audio_src}" style="width:100%; height:42px;"></audio>
        {fallback_note}
    </div>
    <script>
    (function() {{
        const parentWin = window.parent;
        const aud = document.getElementById("aud-{player_id}");
        if (!aud) return;
        if (parentWin._examVolume !== undefined) {{
            aud.volume = parentWin._examVolume;
        }}
        aud.addEventListener("volumechange", () => {{
            parentWin._examVolume = aud.volume;
        }});
    }})();
    </script>
    """
    components.html(html, height=120 if fallback_note else 96, scrolling=True)

# ================= Google Sheets 連線與快取 =================
@st.cache_resource
def get_gsheet_client():
    scopes = [
        "https://www.googleapis.com/auth/spreadsheets",
        "https://www.googleapis.com/auth/drive"
    ]
    creds_dict = dict(st.secrets["gcp_service_account"])
    creds = Credentials.from_service_account_info(creds_dict, scopes=scopes)
    return gspread.authorize(creds)

def get_spreadsheet():
    return get_gsheet_client().open_by_key(SPREADSHEET_ID)

@st.cache_data(ttl=60)
def list_bank_sheets():
    titles = [ws.title for ws in get_spreadsheet().worksheets()]
    banks = [t for t in titles if "題庫" in t]
    return banks if banks else ["題庫_Unit 1"]

@st.cache_data(ttl=60)
def list_roster_sheets():
    titles = [ws.title for ws in get_spreadsheet().worksheets()]
    rosters = [t for t in titles if "名單" in t]
    return rosters if rosters else ["名單_多語英文"]

@st.cache_data(ttl=60)
def load_sheet_data(worksheet_name):
    return get_spreadsheet().worksheet(worksheet_name).get_all_records()

@st.cache_data(ttl=30)
def load_settings():
    try:
        rows = load_sheet_data("測驗設定")
    except Exception:
        return {}
    return {
        str(r.get("設定項目", "")).strip(): str(r.get("設定值", "")).strip()
        for r in rows if str(r.get("設定項目", "")).strip()
    }

def update_setting_in_sheet(updates: dict):
    ws = get_spreadsheet().worksheet("測驗設定")
    all_vals = ws.get_all_values()
    key_to_row = {row[0].strip(): r_idx for r_idx, row in enumerate(all_vals, start=1) if row and r_idx > 1}
    for k, v in updates.items():
        if k in key_to_row:
            ws.update_cell(key_to_row[k], 2, str(v))
        else:
            ws.append_row([k, str(v)])

def append_row_with_retry(worksheet_name, row_values, max_retries=5):
    time.sleep(random.uniform(0.05, 0.25))
    ws = get_spreadsheet().worksheet(worksheet_name)
    for attempt in range(max_retries):
        try:
            ws.append_row(row_values, value_input_option="USER_ENTERED")
            return True
        except Exception as e:
            if attempt == max_retries - 1:
                raise e
            time.sleep((2 ** attempt) + random.uniform(0.5, 1.5))
    return False

# ================= 試卷組裝（100 分自動平均配分 + 支援多段克漏字短文） =================
def get_first_value(row: dict, candidates: list, default=""):
    for c in candidates:
        if c in row and str(row[c]).strip() != "":
            return str(row[c]).strip()
    return default

def build_fill_questions(raw_rows):
    def sort_key(row):
        q_raw = get_first_value(row, ["題號", "編號", "No", "Q"], "0")
        q_num = int(re.sub(r"\D", "", q_raw)) if re.search(r"\d", q_raw) else 999
        return (q_num, q_raw)

    sorted_rows = sorted(raw_rows, key=sort_key)
    audio_url = ""
    questions = []
    idx = 0

    for row in sorted_rows:
        q_num = get_first_value(row, ["題號", "編號", "No", "Q"], str(idx + 1))
        shared = get_first_value(row, ["共享內容", "音檔連結", "音檔網址", "音檔"], "")
        passage_here = ""
        if shared:
            if is_audio_link(shared) and not audio_url:
                audio_url = shared
            elif not is_audio_link(shared):
                passage_here = shared

        prompt_text = get_first_value(row, ["題目內容", "句子", "題目", "題幹", "提示", "問題"], "")
        ans_text = get_first_value(row, ["正解", "答案", "正確答案", "標準答案", "Answer"], "")
        if not ans_text and not prompt_text:
            continue

        questions.append({
            "q_idx": idx,
            "q_num": q_num,
            "passage": passage_here,
            "prompt": prompt_text,
            "correct_text": ans_text,
            "image_url": get_first_value(row, ["圖片網址", "圖片", "圖片連結"], ""),
            "points": 0.0
        })
        idx += 1

    if idx > 0:
        base_pts = round(100.0 / idx, 2)
        allocated = 0.0
        for i, q in enumerate(questions):
            if i < idx - 1:
                q["points"] = base_pts
                allocated += base_pts
            else:
                q["points"] = round(100.0 - allocated, 2)

    return audio_url, questions

# ================= 批改正規化（單字／片語容錯：大小寫、空白、常見標點、分號多格、豎線同義） =================
def normalize_fill_answer(text: str) -> str:
    s = str(text or "").strip().lower()
    s = s.replace("’", "'").replace("‘", "'").replace("`", "'")
    s = re.sub(r'[.,!?;:"“”()\[\]{}。，！？；：（）【】…—–]+', " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s

def score_fill_answer(u_ans: str, c_ans: str):
    """回傳 (得分比例 0.0~1.0, 答對格數, 總格數)。
    支援 `;` / `；` 分隔同一題多格答案，以及 `|` / `/` 分隔同格多組可接受答案。
    多格題即使只填部分空格，答對的格子仍依比例計分（例如 2 格對 1 格給 0.5）。
    """
    c_raw = str(c_ans or "").strip()
    if not c_raw:
        return 0.0, 0, 1
    c_parts = [p.strip() for p in re.split(r"[;；]", c_raw) if p.strip()]
    # 保留空字串以維持學生輸入的欄位對齊（例如 ` ; tennis` 代表第 1 格留空、第 2 格填 tennis）
    u_raw = str(u_ans or "")
    u_parts = [p.strip() for p in re.split(r"[;；]", u_raw)]

    total_blanks = len(c_parts)
    if total_blanks > 1:
        matched = 0
        # 情況 A：學生有使用分號，依欄位順序逐格比對
        if len(u_parts) > 1:
            for i, c_p in enumerate(c_parts):
                u_p = u_parts[i] if i < len(u_parts) else ""
                nu = normalize_fill_answer(u_p)
                accepted = [normalize_fill_answer(a) for a in re.split(r"[|｜/]", c_p) if normalize_fill_answer(a)]
                if nu and nu in accepted:
                    matched += 1
        else:
            # 情況 B：學生只填 1 格（沒打分號），只要符合任一格正解就算對 1 格
            nu = normalize_fill_answer(u_raw)
            if nu:
                for c_p in c_parts:
                    accepted = [normalize_fill_answer(a) for a in re.split(r"[|｜/]", c_p) if normalize_fill_answer(a)]
                    if nu in accepted:
                        matched = 1
                        break
        return matched / total_blanks, matched, total_blanks

    # 單格題
    norm_u = normalize_fill_answer(u_raw)
    accepted = [normalize_fill_answer(a) for a in re.split(r"[|｜/]", c_raw) if normalize_fill_answer(a)]
    is_right = (norm_u != "") and (norm_u in accepted)
    return (1.0 if is_right else 0.0), (1 if is_right else 0), 1

# ================= Session State 初始化 =================
defaults = {
    "stage": "login",
    "pending_student": None,
    "student_id": "",
    "student_name": "",
    "class_name": "",
    "exam_title": "",
    "audio_url": "",
    "questions": [],
    "user_answers": {},
    "score": 0,
    "correct_count": 0,
    "total_q": 0,
    "submitted_records": [],
    "is_teacher": False
}
for k, v in defaults.items():
    if k not in st.session_state:
        st.session_state[k] = v

def grade_and_submit():
    if st.session_state.stage == "done":
        return
    total_q = len(st.session_state.questions)
    correct_count = 0
    earned_pts = 0.0
    max_pts = 0.0
    detail_logs = []

    for q in st.session_state.questions:
        pts = q["points"]
        max_pts += pts
        u_ans = str(st.session_state.user_answers.get(q["q_idx"], "")).strip()
        c_ans = str(q["correct_text"]).strip()
        ratio, matched_blanks, total_blanks = score_fill_answer(u_ans, c_ans)
        q_earned = round(pts * ratio, 2)
        earned_pts += q_earned
        if ratio == 1.0:
            correct_count += 1
            status_icon = "⭕"
        elif ratio > 0.0:
            status_icon = f"△ ({matched_blanks}/{total_blanks})"
        else:
            status_icon = "❌"
        detail_logs.append({
            "題號": q["q_num"],
            "學生作答": u_ans if u_ans else "(未作答)",
            "正確答案": c_ans,
            "得分": f"{q_earned:g}",
            "對錯": status_icon
        })

    final_score = round(earned_pts, 1) if (max_pts > 0 and abs(max_pts - 100) < 0.01) else (round((earned_pts / max_pts) * 100, 1) if max_pts > 0 else 0)
    now_str = datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")
    row_data = [
        now_str,
        st.session_state.exam_title,
        st.session_state.class_name,
        st.session_state.student_id,
        st.session_state.student_name,
        final_score,
        f"{correct_count}/{total_q}",
        "正常交卷",
        0
    ]
    try:
        append_row_with_retry("成績紀錄", row_data)
    except Exception as e:
        st.error(f"成績寫入雲端失敗，請截圖本頁告知老師：{e}")

    st.session_state.score = final_score
    st.session_state.correct_count = correct_count
    st.session_state.total_q = total_q
    st.session_state.submitted_records = detail_logs
    st.session_state.stage = "done"

# ================= 側邊欄：教師管理區 =================
with st.sidebar:
    st.header("👩‍🏫 教師管理區")
    if not st.session_state.is_teacher:
        t_pwd = st.text_input("教師密碼", type="password")
        if st.button("登入後台"):
            if t_pwd.strip() == str(st.secrets.get("ADMIN_PASSWORD", "1234")).strip():
                st.session_state.is_teacher = True
                st.rerun()
            else:
                st.error("密碼錯誤")
    else:
        st.success("已登入教師模式")
        cur_set = load_settings()
        roster_list = list_roster_sheets()
        bank_list = list_bank_sheets()
        cur_roster = cur_set.get("目前名單分頁", roster_list[0])
        cur_bank = cur_set.get("目前題庫分頁", bank_list[0])

        def format_bank_label(sheet_name: str) -> str:
            s = str(sheet_name).strip()
            if s.startswith("題庫_"):
                return s[len("題庫_"):]
            return s.replace("題庫", "", 1).strip(" _-") or s

        with st.form("teacher_ctrl_form"):
            sel_roster = st.selectbox("班級名單分頁", roster_list, index=roster_list.index(cur_roster) if cur_roster in roster_list else 0)
            sel_bank = st.selectbox(
                "題庫分頁（12 回各自獨立分頁）",
                bank_list,
                index=bank_list.index(cur_bank) if cur_bank in bank_list else 0,
                format_func=format_bank_label,
            )
            sel_title = st.text_input("測驗名稱", value=cur_set.get("測驗名稱", "多語英文聽力填空"))
            sel_open = st.checkbox("開放學生登入作答", value=cur_set.get("開放測驗", "TRUE").upper() in ("TRUE", "YES", "1", "是"))
            sel_review = st.checkbox("開放交卷後檢討答案", value=cur_set.get("開放檢討答案", "FALSE").upper() in ("TRUE", "YES", "1", "是"))
            save_btn = st.form_submit_button("💾 儲存設定", use_container_width=True)

        if save_btn:
            try:
                update_setting_in_sheet({
                    "目前名單分頁": sel_roster,
                    "目前題庫分頁": sel_bank,
                    "測驗名稱": sel_title.strip() or sel_bank,
                    "開放測驗": "TRUE" if sel_open else "FALSE",
                    "開放檢討答案": "TRUE" if sel_review else "FALSE"
                })
                st.cache_data.clear()
                st.success("✅ 設定已更新！")
            except Exception as e:
                st.error(f"儲存失敗：{e}")

        if st.button("🔄 強制清除快取", use_container_width=True):
            st.cache_data.clear()
            st.success("已清除快取！")
        if st.button("登出教師模式", use_container_width=True):
            st.session_state.is_teacher = False
            st.rerun()

    st.divider()
    st.caption(f"系統版本：{APP_VERSION}")

# ================= 階段 1：登入頁 =================
if st.session_state.stage == "login":
    settings = load_settings()
    exam_open = settings.get("開放測驗", "TRUE").upper() in ("TRUE", "YES", "1", "是")
    exam_title = settings.get("測驗名稱", "多語英文聽力填空")
    roster_sheet = settings.get("目前名單分頁", list_roster_sheets()[0])
    bank_sheet = settings.get("目前題庫分頁", list_bank_sheets()[0])
    st.title(f"🎧 {exam_title}")
    st.markdown(f'<div class="ver-badge">版本：{APP_VERSION}</div>', unsafe_allow_html=True)

    if not exam_open:
        st.warning("🔒 目前尚未開放測驗，請等候老師宣布開始。")
        st.stop()

    render_sound_test_widget()

    if st.session_state.pending_student is None:
        with st.form("login_form"):
            sid_input = st.text_input("請輸入學號").strip().upper()
            submitted = st.form_submit_button("🔍 查詢學號並確認姓名", type="primary", use_container_width=True)

        if submitted:
            if not sid_input:
                st.error("請輸入學號！")
            else:
                try:
                    roster = load_sheet_data(roster_sheet)
                except Exception as e:
                    st.error(f"讀取名單「{roster_sheet}」失敗：{e}")
                    st.stop()
                student_row = next((r for r in roster if str(r.get("學號", "")).strip().upper() == sid_input), None)
                if not student_row:
                    st.error(f"在「{roster_sheet}」中找不到此學號。")
                else:
                    st.session_state.pending_student = {
                        "id": sid_input,
                        "name": str(student_row.get("姓名", "")).strip(),
                        "class_name": str(student_row.get("班級", roster_sheet.replace("名單_", ""))).strip(),
                    }
                    st.rerun()
    else:
        ps = st.session_state.pending_student
        st.info(
            f"### 👤 請確認您的身分\n"
            f"* **班級：** {ps['class_name']}\n"
            f"* **學號：** {ps['id']}\n"
            f"* **姓名：** {ps['name']}"
        )
        col1, col2 = st.columns(2)
        with col1:
            if st.button("✅ 確認是我本人，開始作答", type="primary", use_container_width=True):
                try:
                    raw_rows = load_sheet_data(bank_sheet)
                except Exception as e:
                    st.error(f"讀取題庫「{bank_sheet}」失敗：{e}")
                    st.stop()
                audio_url, questions = build_fill_questions(raw_rows)
                if not questions:
                    st.error(f"題庫「{bank_sheet}」內沒有題目。")
                else:
                    st.session_state.student_id = ps["id"]
                    st.session_state.student_name = ps["name"]
                    st.session_state.class_name = ps["class_name"]
                    st.session_state.exam_title = exam_title
                    st.session_state.audio_url = audio_url
                    st.session_state.questions = questions
                    st.session_state.user_answers = {}
                    st.session_state.pending_student = None
                    st.session_state.stage = "quiz"
                    st.rerun()
        with col2:
            if st.button("↩️ 不是我，重新輸入", use_container_width=True):
                st.session_state.pending_student = None
                st.rerun()

# ================= 階段 2：作答頁（免全螢幕、免警示） =================
elif st.session_state.stage == "quiz":
    st.title(f"🎧 {st.session_state.exam_title}")
    st.markdown(f'<div class="ver-badge">版本：{APP_VERSION}</div>', unsafe_allow_html=True)
    st.caption(f"考生：**{st.session_state.student_name} ({st.session_state.student_id})** — {st.session_state.class_name}")

    if st.session_state.audio_url:
        render_audio_player(st.session_state.audio_url, player_id="lite_main_audio")

    st.divider()

    for q in st.session_state.questions:
        if q.get("passage"):
            st.markdown(f"#### 📄 克漏字題目（第 {q['q_num']} 題起）")
            safe_text = (
                str(q["passage"])
                .replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace("\n", "<br>")
            )
            st.markdown(
                f'<div style="background:#eef6ff;border-left:4px solid #0d6efd;'
                f'border-radius:8px;padding:12px 14px;line-height:1.75;color:#0f172a;margin-bottom:10px;">'
                f'{safe_text}</div>',
                unsafe_allow_html=True,
            )
        if q.get("image_url"):
            st.image(normalize_gdrive_url(q["image_url"], mode="image"), use_container_width=True)
        q_label = f"**第 {q['q_num']} 題**"
        if q["prompt"]:
            q_label += f"：{q['prompt']}"
        q_label += f"  `({q['points']:g} 分)`"
        prev_val = str(st.session_state.user_answers.get(q["q_idx"], ""))
        ans_input = st.text_input(q_label, value=prev_val, placeholder="請輸入答案", key=f"lite_q_{q['q_idx']}")
        st.session_state.user_answers[q["q_idx"]] = ans_input.strip()

    st.divider()
    total_q = len(st.session_state.questions)
    answered = sum(1 for v in st.session_state.user_answers.values() if str(v).strip() != "")
    st.caption(f"作答進度：{answered} / {total_q} 題")

    confirm_submit = st.checkbox("☑️ 我已檢查所有答案，確認要送出試卷（交卷後無法修改）")
    if st.button("✅ 確認交卷", type="primary", use_container_width=True, disabled=not confirm_submit):
        grade_and_submit()
        st.rerun()

# ================= 階段 3：交卷完成頁 =================
elif st.session_state.stage == "done":
    st.success("🎉 已完成交卷！")
    col1, col2 = st.columns(2)
    with col1:
        st.metric("測驗得分", f"{st.session_state.score:g} 分")
    with col2:
        st.metric("答對題數", f"{st.session_state.correct_count} / {st.session_state.total_q}")

    show_ans = load_settings().get("開放檢討答案", "FALSE").upper() in ("TRUE", "YES", "1", "是")
    if show_ans:
        st.subheader("📋 作答結果與正確答案")
        df_res = pd.DataFrame(st.session_state.submitted_records)
        st.markdown(
            df_res.to_html(index=False, escape=True),
            unsafe_allow_html=True
        )
    else:
        st.info("🔒 目前尚未開放檢討答案。")
