import os
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, Response
from google import genai
from google.genai import types
from pydantic import BaseModel
import io
import csv
from datetime import datetime
import re
import unicodedata
from typing import List, Optional
from google.cloud import firestore
import time
import math


# --- 🚀 初期設定 ---
app = Flask(__name__)

# Securely load from environment variables (no hardcoded secrets)
app.secret_key = os.environ.get('FLASK_SECRET_KEY')
if not app.secret_key:
    raise ValueError("CRITICAL: FLASK_SECRET_KEY is missing.")

APP_PASSWORD = os.environ.get('APP_PASSWORD')
if not APP_PASSWORD:
    raise ValueError("CRITICAL: APP_PASSWORD is missing.")

# Firestoreクライアントの初期化
db = firestore.Client()

# 🌟 Vertex AI経由のGenaiクライアント初期化（asia-northeast1）
PROJECT_ID = os.environ.get('GOOGLE_CLOUD_PROJECT', 'commanding-fact-481507-n7')
client = genai.Client(
    vertexai=True, 
    project=PROJECT_ID,
    location='global' 
)

# --- 🔒 認証 & PWAルート制御 (Before Request) ---
@app.before_request
def check_authentication():
    # パスワード不要でアクセスできる公開パス（PWA必須ファイルを含む）
    public_paths = ['/login', '/manifest.json', '/sw.js']
    
    # 公開パス、または /static/ 配下のファイルは認証をスキップ
    if request.path in public_paths or request.path.startswith('/static/'):
        return
    
    # ログインセッションがない場合は /login へリダイレクト
    if not session.get('logged_in'):
        return redirect(url_for('login'))

# --- 🔑 ログイン関連ルート ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        password = request.form.get('password')
        if password == APP_PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('index'))
        else:
            error = 'パスワードが間違っています。'
            
    return render_template('login.html', error=error)

@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    return redirect(url_for('login'))

# ==========================================
# 1. Pydantic スキーマ定義 (Gemini構造化出力用)
# ==========================================
def parse_yen_amount(v) -> int:
    """Safely cleans currency strings like '¥7,429', '-100', 'ー100', or '7429' into integers."""
    if v is None:
        return 0
    if isinstance(v, int):
        return v
    
    cleaned = str(v).strip()
    # Handle Japanese minus sign or standard hyphen
    is_negative = cleaned.startswith('-') or cleaned.startswith('ー') or cleaned.startswith('−')
    
    # Remove currency symbols, commas, and signs for digit extraction
    digits = ''.join(ch for ch in cleaned if ch.isdigit())
    if not digits:
        return 0
    
    val = int(digits)
    return -val if is_negative else val


# --- 📋 カテゴリの選択肢を明確にした Pydantic スキーマ ---
class ReceiptItem(BaseModel):
    name: str
    category: str
    taxRate: Optional[float] = 0.10
    amount: int

class ReceiptAnalysis(BaseModel):
    store_name: str
    date: str
    subtotal_amount: int
    tax: int
    total_amount: int
    items: List[ReceiptItem]  

# --- 📅 日付標準化関数 ---
def standardize_date(date_str):
    if not date_str or str(date_str).strip() in ["", "0", "null", "None", "0000-00-00"]:
        return datetime.now().strftime('%Y-%m-%d')
    
    str_val = str(date_str).strip()
    normalized = unicodedata.normalize('NFKC', str_val)
    match = re.search(r'(\d{4})[^\d]?(\d{1,2})[^\d]?(\d{1,2})?', normalized)
    if match:
        year = match.group(1)
        month = match.group(2).zfill(2)
        day = match.group(3).zfill(2) if match.lastindex >= 3 and match.group(3) else '01'
        return f"{year}-{month}-{day}"
        
    return datetime.now().strftime('%Y-%m-%d')

# --- 🏠 メイン画面（サマリー表示） ---
@app.route('/')
def index():
    try:
        # Firestoreからレシートデータを新しい順に取得
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        
        expenses_list = []
        total_amount = 0
        total_tax = 0
        
        for doc in docs:
            data = doc.to_dict()
            doc_id = doc.id
            
            raw_date = data.get('date', '')
            clean_date = standardize_date(raw_date)
            
            items = data.get('items', [])
            first_category = items[0].get('category', '食費') if items else 'その他'
            
            # 各項目の数値を取得（安全にパース）
            amt = int(data.get('total_amount', 0) or 0)
            tax = int(data.get('tax', 0) or 0)
            
            # 全体の合計に加算
            total_amount += amt
            total_tax += tax
            
            formatted_item = {
                '_serverId': doc_id,
                'id': doc_id,
                '日付': clean_date,
                '店舗名': data.get('store_name', '店舗名未設定'),
                '金額 (¥)': amt,
                '内消費税 (¥)': tax,
                'カテゴリ': first_category,
                'items': items
            }
            
            expenses_list.append(formatted_item)
            
        # 🌟 total_amount と total_tax もテンプレートに渡す
        return render_template(
            'index.html', 
            expenses=expenses_list,
            total_amount=total_amount,
            total_tax=total_tax
        )
    except Exception as e:
        print(f"🔥 Index Error: {e}")
        return render_template('index.html', expenses=[], total_amount=0, total_tax=0, error=str(e))

def parse_tax_rate(tax_rate):
    """Safely parses tax rates whether they are floats, ints, or strings like '10%', '8%', '0%'."""
    if tax_rate is None or tax_rate == "":
        return 0.08
    if isinstance(tax_rate, (int, float)):
        if tax_rate >= 1: # e.g. 10 or 8
            return tax_rate / 100.0
        return float(tax_rate)
    
    # Clean string representation (e.g., "10%", "10％", "0.0")
    s = str(tax_rate).strip().replace('%', '').replace('％', '')
    try:
        val = float(s)
        if val >= 1: # e.g. "10" or "8"
            return val / 100.0
        return val
    except (ValueError, TypeError):
        return 0.08

def validate_and_fix_receipt_totals(data, tax_mode="inclusive"):
    """
    Reconciles subtotal, tax, and total according to tax_mode ('inclusive' or 'exclusive').
    """
    mode = (tax_mode or data.get("tax_mode") or "inclusive").strip().lower()
    if mode not in ("inclusive", "exclusive"):
        mode = "inclusive"

    items = data.get("items", [])
    store_name = str(data.get("store_name", ""))

    subtotal_0 = 0.0
    subtotal_8 = 0.0
    subtotal_10 = 0.0

    for item in items:
        amount = float(item.get("amount", 0) or 0)
        category = str(item.get("category", ""))
        item_name = str(item.get("name", ""))
        raw_tax = item.get("taxRate") if item.get("taxRate") is not None else item.get("tax_rate", 0.08)

        medical_keywords = ["医療", "薬", "病院", "クリニック", "医院", "調剤", "診察", "処方"]
        is_medical = any(kw in category or kw in store_name or kw in item_name for kw in medical_keywords)

        if is_medical:
            tax_rate_float = 0.0
        else:
            tax_rate_float = parse_tax_rate(raw_tax)

        if tax_rate_float == 0 or tax_rate_float == 0.0:
            subtotal_0 += amount
        elif tax_rate_float >= 0.10:
            subtotal_10 += amount
        else:
            subtotal_8 += amount

    items_sum = int(round(sum(float(item.get("amount", 0) or 0) for item in items)))
    bracket_tax = int(math.floor(subtotal_8 * 0.08) + math.floor(subtotal_10 * 0.10))

    raw_tax_val = data.get("tax")
    has_explicit_tax = raw_tax_val is not None and str(raw_tax_val).strip() != ""
    explicit_tax = int(round(float(raw_tax_val))) if has_explicit_tax else 0

    if mode == "inclusive":
        raw_total = data.get("total_amount")
        total_amount = int(round(float(raw_total))) if raw_total not in (None, "") else items_sum
        if not total_amount and items_sum:
            total_amount = items_sum

        tax_amount = explicit_tax if explicit_tax > 0 else bracket_tax
        subtotal_amount = max(0, total_amount - tax_amount)
    else:
        raw_subtotal = data.get("subtotal_amount")
        subtotal_amount = int(round(float(raw_subtotal))) if raw_subtotal not in (None, "") else items_sum
        if not subtotal_amount and items_sum:
            subtotal_amount = items_sum

        tax_amount = explicit_tax if explicit_tax > 0 else bracket_tax
        total_amount = subtotal_amount + tax_amount

    data["tax_mode"] = mode
    data["subtotal_amount"] = subtotal_amount
    data["tax"] = tax_amount
    data["total_amount"] = total_amount

    print(
        f"🔧 Receipt Math ({mode}) -> Subtotal: ¥{subtotal_amount} | "
        f"Tax: ¥{tax_amount} | Total: ¥{total_amount}"
    )
    return data

TAX_MODE_INSTRUCTIONS = {
    "inclusive": (
        "TAX MODE - 内税 (TAX-INCLUDED PRICES): "
        "All printed prices and the receipt's paid total ALREADY include consumption tax. "
        "Set 'total_amount' to the actual yen amount paid on the receipt (for example, ¥1,625 if ¥1,625 is the total paid). "
        "NEVER calculate 'total_amount' as item sum + tax or subtotal + tax in inclusive mode. "
        "Record any printed tax amount (such as 内消費税等) in 'tax', and set 'subtotal_amount' to (total_amount - tax) unless a pre-tax subtotal is explicitly printed. "
        "Do NOT include tax, subtotal, discount, or payment summary lines in 'items'."
    ),
    "exclusive": (
        "TAX MODE - 外税 (TAX-EXCLUDED ITEM PRICES): "
        "Item amounts on the receipt are pre-tax (税抜) unless explicitly marked otherwise. "
        "Record each item's printed yen amount in 'amount', record the consumption tax amount in 'tax', "
        "and set 'total_amount' to the receipt's paid total (or subtotal + tax if a paid total is not printed). "
        "Do NOT include subtotal, tax, or payment lines in 'items'."
    ),
}


def build_receipt_prompt(tax_mode: str = "inclusive") -> str:
    mode_rule = TAX_MODE_INSTRUCTIONS.get(tax_mode, TAX_MODE_INSTRUCTIONS["inclusive"])
    return (
        "You are a strict OCR transcription machine. "
        "Return ONLY a JSON object with EXACTLY these keys: "
        "'store_name' (string), 'date' (string YYYY-MM-DD), 'subtotal_amount' (integer yen), "
        "'tax' (integer yen), 'total_amount' (integer yen), and 'items' (array of objects, "
        "each having 'name' string with SKUs removed, 'category' string, 'taxRate' float [0.08 or 0.10, or empty/null for discounts], "
        "and 'amount' integer yen). "
        "CATEGORIZATION & TAX RULES: "
        "1. CATEGORIES: Assign accurate Japanese category names such as '食料品' (food/beverages), '衣服・美容' (apparel/cosmetics), "
        "'日用品' (household goods), '交通' (transport), or 'エンタメ' (entertainment). Do NOT default everything to Food. "
        "2. TAX RATES: Assign taxRate: 0.08 for food/beverages (食料品, 惣菜) and taxRate: 0.10 for standard items (clothing, beauty, alcohol, sundries). "
        "For discount lines, set taxRate to null or 0.0 and amount to negative (e.g., -100). "
        "3. EXTRACTION: Transcribe item names and amounts accurately from the receipt image. "
        "4. Medical expenses (病院・調剤薬局の処方箋) and tax-exempt items (レジ袋・切手・商品券など) must have 'taxRate' set to 0.0. "
        + mode_rule
    )

def analyze_receipt_with_retry(
    image_bytes,
    mime_type="image/jpeg",
    max_retries=3,
    tax_mode="inclusive",
):
    if not mime_type or mime_type not in ["image/jpeg", "image/png", "image/webp", "image/heic"]:
        mime_type = "image/jpeg"

    image_part = types.Part.from_bytes(
        data=image_bytes,
        mime_type=mime_type,
    )

    prompt = build_receipt_prompt(tax_mode)        
    
    for attempt in range(max_retries):
        try:
            print(f"🔄 Receipt analysis attempt {attempt + 1} of {max_retries}...")
            
            MODEL_NAME = "gemini-3.8-flash"

            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=[image_part, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ReceiptAnalysis,
                    thinking_config=types.ThinkingConfig(thinking_level="LOW")
                )
            )
            
            if response and response.parsed is not None:
                # Convert Pydantic model to dict immediately
                if hasattr(response.parsed, 'model_dump'):
                    raw_dict = response.parsed.model_dump()
                elif hasattr(response.parsed, 'dict'):
                    raw_dict = response.parsed.dict()
                else:
                    raw_dict = dict(response.parsed)
                
                # Enforce Python math reconciliation on the dict
                cleaned_dict = validate_and_fix_receipt_totals(raw_dict, tax_mode=tax_mode)
                return cleaned_dict

        except Exception as e:
            print(f"⚠️ Attempt {attempt + 1} failed with error: {str(e)}")
            import traceback
            traceback.print_exc()
            time.sleep(2 ** attempt)

    raise RuntimeError("Failed to analyze receipt after multiple attempts.")


@app.route('/scan', methods=['POST'])
def scan_receipt():
    try:
        if 'receipt_image' not in request.files:
            return jsonify({"error": "No image uploaded"}), 400
            
        file = request.files['receipt_image']
        image_bytes = file.read()
        mime_type = file.content_type
        
        analysis_response = analyze_receipt_with_retry(image_bytes, mime_type)
        data = analysis_response.parsed
        
        return render_template('index.html', receipt=data)
        
    except Exception as e:
        print(f"❌ Error in scan_receipt: {str(e)}")
        return jsonify({"error": str(e)}), 500

@app.route("/api/analyze-receipt", methods=["POST"])
def analyze_receipt():
    if "receipt_image" not in request.files:
        return jsonify({"success": False, "error": "No image file uploaded"}), 400

    tax_mode = (request.form.get("tax_mode") or "inclusive").strip().lower()
    if tax_mode not in ("inclusive", "exclusive"):
        tax_mode = "inclusive"

    file = request.files["receipt_image"]
    image_bytes = file.read()
    mime_type = file.content_type

    try:
        # Returns the fully reconciled dictionary directly
        cleaned_data = analyze_receipt_with_retry(
            image_bytes,
            mime_type,
            tax_mode=tax_mode,
        )

        return jsonify({
            "success": True,
            "data": cleaned_data,
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500

def calculate_category_summary(expenses):
    """
    Aggregates category totals from item-level breakdowns within each receipt:
    - Iterates through the 'items' array of each receipt document.
    - Sums item-level amounts by category.
    - Tracks item counts for clean UI badge displays.
    """
    summary = {}
    
    for exp in expenses:
        items = exp.get('items', [])
        for item in items:
            cat = item.get('category') or item.get('カテゴリ') or 'その他'
            #amount = float(item.get('amount', 0) or 0)
            amount = int(round(item.get('amount', 0) or 0))
            
            if cat not in summary:
                summary[cat] = {
                    'amount': 0,
                    'count': 0
                }
                
            summary[cat]['amount'] += amount
            #summary[cat]['count'] += 1
            if amount > 0: summary[cat]['count'] += 1
            
    return summary  
  
@app.route('/add_receipt', methods=['POST'])
@app.route('/api/save', methods=['POST'])  # フロントエンドがどちらを叩いても対応できるように両方設置
def add_receipt():
    try:
        # JSON または Form Data のどちらでも受け取れるようにする
        if request.is_json:
            req_data = request.json or {}
            store_name = (req_data.get('store_name') or '店舗名未設定').strip()
            raw_date = req_data.get('date', '')
            tax = int(req_data.get('tax', 0) or 0)
            tax_mode = (req_data.get('tax_mode') or 'inclusive').strip().lower()
            items = req_data.get('items', [])
        else:
            store_name = (request.form.get('store_name') or '店舗名未設定').strip()
            raw_date = request.form.get('date', '')
            tax = int(request.form.get('tax', 0) or 0)
            tax_mode = (request.form.get('tax_mode') or 'inclusive').strip().lower()

            names = request.form.getlist('item_name[]')
            amounts = request.form.getlist('item_amount[]') or request.form.getlist('item_price[]')
            categories = request.form.getlist('item_category[]')
            tax_rates = request.form.getlist('item_tax_rate[]')

            items = []
            for idx, (name, amount_str, category) in enumerate(zip(names, amounts, categories)):
                if name and name.strip():
                    item_entry = {
                        'name': name.strip(),
                        'amount': int(amount_str) if amount_str else 0,
                        'category': category.strip() if category else '食費',
                    }
                    if idx < len(tax_rates) and tax_rates[idx] != '':
                        try:
                            item_entry['tax_rate'] = float(tax_rates[idx])
                        except ValueError:
                            pass
                    items.append(item_entry)

        if tax_mode not in ('inclusive', 'exclusive'):
            tax_mode = 'inclusive'

        date_str = standardize_date(raw_date)

        # 品目の合計計算（外税は税抜品目合計＋消費税、内税は税込品目合計）
        items_total = sum(int(item.get('amount', 0) or 0) for item in items)
        total_amount = (items_total + tax) if tax_mode == 'exclusive' else items_total

        # 🔍 重複チェック (Duplicate Check)
        existing_query = (
            db.collection('expenses')
            .where('date', '==', date_str)
            .where('store_name', '==', store_name)
            .where('total_amount', '==', int(total_amount))
            .limit(1)
            .stream()
        )

        if any(existing_query):
            return jsonify({
                'success': False,
                'duplicate': True,
                'error': f'【重複検知】{date_str} の「{store_name}」（¥{total_amount:,}）はすでに登録されています。'
            }), 409  # Conflict status

        # Firestore (expenses コレクション) に保存
        db.collection('expenses').add({
            'store_name': store_name,
            'date': date_str,
            'tax': tax,
            'tax_mode': tax_mode,
            'subtotal_amount': items_total,
            'total_amount': int(total_amount),
            'items': items,
            'created_at': firestore.SERVER_TIMESTAMP
        })

        # 1. Fetch all expenses from Firestore
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        updated_expenses = []
        for doc in docs:
            item = doc.to_dict()
            item['id'] = doc.id
            updated_expenses.append(item)

        # 2. Calculate category breakdown summary
        category_summary = calculate_category_summary(updated_expenses)

        # 3. Return JSON response
        return jsonify({
            'success': True,
            'expenses': updated_expenses,
            'category_summary': category_summary
        })

    except Exception as e:
        print(f"🔥 Save Error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500


@app.route('/api/expenses', methods=['GET'])
def api_get_expenses():
    try:
        docs = db.collection('expenses').stream()
        expenses_list = []
        for doc in docs:
            item = doc.to_dict()
            item['id'] = doc.id
            expenses_list.append(item)
        return jsonify({'success': True, 'expenses': expenses_list})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
# --- 🗑️ 個別削除 API (FirestoreのドキュメントIDを使用) ---
@app.route('/api/delete', methods=['POST'])
def api_delete():
    req = request.json
    doc_id = req.get('id')  # フロントエンドから Firestore のドキュメントIDを受け取る想定
    
    if not doc_id:
        return jsonify({'success': False, 'error': '削除対象のIDが指定されていません'}), 400
        
    try:
        # Firestore上のドキュメントを直接削除
        db.collection('expenses').document(doc_id).delete()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 🗑️ 全削除 API ---
@app.route('/api/delete-all', methods=['POST'])
def api_delete_all():
    try:
        # 'expenses' コレクション内のすべてのドキュメントを取得して一括削除
        docs = db.collection('expenses').stream()
        batch = db.batch()
        count = 0
        for doc in docs:
            batch.delete(doc.reference)
            count += 1
            # Firestoreのバッチ制限（500件）対策として分割処理する場合もありますが、まずはシンプルに
        batch.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 📥 CSV エクスポート (マルチカテゴリ・Firestore対応版) ---
@app.route('/api/export-csv')
def export_csv():
    month = request.args.get('month', 'ALL')
    
    try:
        # Firestoreからデータを取得
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        
        output = io.StringIO()
        writer = csv.writer(output)
        # ヘッダー行（品目単位やレシート単位など、お好みに合わせて調整可能）
        writer.writerow(['日付', '店舗名', '品目名', 'カテゴリ', '金額 (¥)', '消費税 (¥)', '合計金額 (¥)'])
        
        for doc in docs:
            item_data = doc.to_dict()
            date = item_data.get('date', '')
            
            # 月指定フィルター
            if month != 'ALL' and not date.startswith(month):
                continue
                
            store_name = item_data.get('store_name', '')
            tax = item_data.get('tax', 0)
            total_amount = item_data.get('total_amount', 0)
            items = item_data.get('items', [])
            
            # レシート内の各品目行をCSVに出力する場合
            if items:
                for itm in items:
                    writer.writerow([
                        date,
                        store_name,
                        itm.get('name', ''),
                        itm.get('category', ''),
                        itm.get('amount', 0),
                        tax,
                        total_amount
                    ])
            else:
                # 品目がない場合のフォールバック
                writer.writerow([date, store_name, '-', '-', 0, tax, total_amount])
                
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment;filename=expenses_{month}.csv"}
        )
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


# --- 📱 PWA用ファイルの明示的ルーティング ---
@app.route('/manifest.json')
def serve_manifest():
    return app.send_static_file('manifest.json')

@app.route('/sw.js')
def serve_sw():
    return app.send_static_file('sw.js')

# --- 🚀 サーバー起動 (Cloud RunのPORT環境変数に対応) ---
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))mport os
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, Response
from google import genai
from google.genai import types
from pydantic import BaseModel
import io
import csv
from datetime import datetime
import re
import unicodedata
from typing import List, Optional
from google.cloud import firestore
import time
import math


# --- 🚀 初期設定 ---
app = Flask(__name__)

# Securely load from environment variables (no hardcoded secrets)
app.secret_key = os.environ.get('FLASK_SECRET_KEY')
if not app.secret_key:
    raise ValueError("CRITICAL: FLASK_SECRET_KEY is missing.")

APP_PASSWORD = os.environ.get('APP_PASSWORD')
if not APP_PASSWORD:
    raise ValueError("CRITICAL: APP_PASSWORD is missing.")

# Firestoreクライアントの初期化
db = firestore.Client()

# 🌟 Vertex AI経由のGenaiクライアント初期化（asia-northeast1）
PROJECT_ID = os.environ.get('GOOGLE_CLOUD_PROJECT', 'commanding-fact-481507-n7')
client = genai.Client(
    vertexai=True, 
    project=PROJECT_ID,
    location='global' 
)

# --- 🔒 認証 & PWAルート制御 (Before Request) ---
@app.before_request
def check_authentication():
    # パスワード不要でアクセスできる公開パス（PWA必須ファイルを含む）
    public_paths = ['/login', '/manifest.json', '/sw.js']
    
    # 公開パス、または /static/ 配下のファイルは認証をスキップ
    if request.path in public_paths or request.path.startswith('/static/'):
        return
    
    # ログインセッションがない場合は /login へリダイレクト
    if not session.get('logged_in'):
        return redirect(url_for('login'))

# --- 🔑 ログイン関連ルート ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        password = request.form.get('password')
        if password == APP_PASSWORD:
            session['logged_in'] = True
            return redirect(url_for('index'))
        else:
            error = 'パスワードが間違っています。'
            
    return render_template('login.html', error=error)

@app.route('/logout')
def logout():
    session.pop('logged_in', None)
    return redirect(url_for('login'))

# ==========================================
# 1. Pydantic スキーマ定義 (Gemini構造化出力用)
# ==========================================
def parse_yen_amount(v) -> int:
    """Safely cleans currency strings like '¥7,429', '-100', 'ー100', or '7429' into integers."""
    if v is None:
        return 0
    if isinstance(v, int):
        return v
    
    cleaned = str(v).strip()
    # Handle Japanese minus sign or standard hyphen
    is_negative = cleaned.startswith('-') or cleaned.startswith('ー') or cleaned.startswith('−')
    
    # Remove currency symbols, commas, and signs for digit extraction
    digits = ''.join(ch for ch in cleaned if ch.isdigit())
    if not digits:
        return 0
    
    val = int(digits)
    return -val if is_negative else val

# --- 📋 カテゴリの選択肢を明確にした Pydantic スキーマ ---
class ReceiptItem(BaseModel):
    name: str
    category: str
    taxRate: Optional[float] = 0.10
    amount: int

class ReceiptAnalysis(BaseModel):
    store_name: str
    date: str
    subtotal_amount: int
    tax: int
    total_amount: int
    items: List[ReceiptItem]  

# --- 📅 日付標準化関数 ---
def standardize_date(date_str):
    if not date_str or str(date_str).strip() in ["", "0", "null", "None", "0000-00-00"]:
        return datetime.now().strftime('%Y-%m-%d')
    
    str_val = str(date_str).strip()
    normalized = unicodedata.normalize('NFKC', str_val)
    match = re.search(r'(\d{4})[^\d]?(\d{1,2})[^\d]?(\d{1,2})?', normalized)
    if match:
        year = match.group(1)
        month = match.group(2).zfill(2)
        day = match.group(3).zfill(2) if match.lastindex >= 3 and match.group(3) else '01'
        return f"{year}-{month}-{day}"
        
    return datetime.now().strftime('%Y-%m-%d')

# --- 🏠 メイン画面（サマリー表示） ---
@app.route('/')
def index():
    try:
        # Firestoreからレシートデータを新しい順に取得
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        
        expenses_list = []
        total_amount = 0
        total_tax = 0
        
        for doc in docs:
            data = doc.to_dict()
            doc_id = doc.id
            
            raw_date = data.get('date', '')
            clean_date = standardize_date(raw_date)
            
            items = data.get('items', [])
            first_category = items[0].get('category', '食費') if items else 'その他'
            
            # 各項目の数値を取得（安全にパース）
            amt = int(data.get('total_amount', 0) or 0)
            tax = int(data.get('tax', 0) or 0)
            
            # 全体の合計に加算
            total_amount += amt
            total_tax += tax
            
            formatted_item = {
                '_serverId': doc_id,
                'id': doc_id,
                '日付': clean_date,
                '店舗名': data.get('store_name', '店舗名未設定'),
                '金額 (¥)': amt,
                '内消費税 (¥)': tax,
                'カテゴリ': first_category,
                'items': items
            }
            
            expenses_list.append(formatted_item)
            
        # 🌟 total_amount と total_tax もテンプレートに渡す
        return render_template(
            'index.html', 
            expenses=expenses_list,
            total_amount=total_amount,
            total_tax=total_tax
        )
    except Exception as e:
        print(f"🔥 Index Error: {e}")
        return render_template('index.html', expenses=[], total_amount=0, total_tax=0, error=str(e))

def parse_tax_rate(tax_rate):
    """Safely parses tax rates whether they are floats, ints, or strings like '10%', '8%', '0%'."""
    if tax_rate is None or tax_rate == "":
        return 0.08
    if isinstance(tax_rate, (int, float)):
        if tax_rate >= 1: # e.g. 10 or 8
            return tax_rate / 100.0
        return float(tax_rate)
    
    # Clean string representation (e.g., "10%", "10％", "0.0")
    s = str(tax_rate).strip().replace('%', '').replace('％', '')
    try:
        val = float(s)
        if val >= 1: # e.g. "10" or "8"
            return val / 100.0
        return val
    except (ValueError, TypeError):
        return 0.08

def validate_and_fix_receipt_totals(data):
    """
    Takes a receipt dictionary, strictly recalculates subtotal, tax, and total 
    using Japanese bracket-level math flooring, completely overriding LLM OCR drift.
    """
    items = data.get('items', [])
    store_name = str(data.get('store_name', ''))
    
    subtotal_0 = 0
    subtotal_8 = 0
    subtotal_10 = 0
    
    for item in items:
        amount = float(item.get('amount', 0))
        category = str(item.get('category', ''))
        item_name = str(item.get('name', ''))
        raw_tax = item.get('taxRate') if item.get('taxRate') is not None else item.get('tax_rate', 0.08)
        
        # 🔑 BULLETPROOF 0% CHECK: Catch medical keywords in category, store name, or item name
        medical_keywords = ['医療', '薬', '病院', 'クリニック', '医院', '調剤', '診察', '処方']
        is_medical = any(kw in category or kw in store_name or kw in item_name for kw in medical_keywords)
        
        if is_medical:
            tax_rate_float = 0.0
        else:
            tax_rate_float = parse_tax_rate(raw_tax)
        
        # Categorize amount by tax bracket
        if tax_rate_float == 0 or tax_rate_float == 0.0:
            subtotal_0 += amount    # 0% tax items -> ¥0 tax
        elif tax_rate_float >= 0.10:
            subtotal_10 += amount   # 10% standard tax
        else:
            subtotal_8 += amount    # 8% reduced tax
                
    # 1. Calculate exact total subtotal
    subtotal_amount = sum(float(item.get('amount', 0)) for item in items)
        
    # 2. Calculate tax per bracket independently using standard Japanese flooring (Math.floor)
    tax_8 = math.floor(subtotal_8 * 0.08)
    tax_10 = math.floor(subtotal_10 * 0.10)
    calculated_tax = int(tax_8 + tax_10)
        
    # 3. Calculate exact total
    calculated_total = int(subtotal_amount + calculated_tax)
    
    # 4. Force override dictionary values
    data['subtotal_amount'] = int(subtotal_amount)
    data['tax'] = calculated_tax
    data['total_amount'] = calculated_total
    
    print(f"🔧 Python Bracket Math Reconciliation -> Subtotal: ¥{subtotal_amount} + Tax: ¥{calculated_tax} = Total: ¥{calculated_total}")
    return data

def analyze_receipt_with_retry(image_bytes, mime_type="image/jpeg", max_retries=3):
    if not mime_type or mime_type not in ["image/jpeg", "image/png", "image/webp", "image/heic"]:
        mime_type = "image/jpeg"

    image_part = types.Part.from_bytes(
        data=image_bytes,
        mime_type=mime_type,
    )

    prompt = (
        "You are a strict OCR transcription machine. "
        "Return ONLY a JSON object with EXACTLY these keys: "
        "'store_name' (string), 'date' (string YYYY-MM-DD), 'subtotal_amount' (integer yen), "
        "'tax' (integer yen), 'total_amount' (integer yen), and 'items' (array of objects, "
        "each having 'name' string with SKUs removed, 'category' string, 'taxRate' float [0.08 or 0.10, or empty/null for discounts], "
        "and 'amount' integer yen). "
        "CATEGORIZATION & TAX RULES: "
        "1. CATEGORIES: Assign accurate Japanese category names such as '食料品' (food/beverages), '衣服・美容' (apparel/cosmetics), "
        "'日用品' (household goods), '交通' (transport), or 'エンタメ' (entertainment). Do NOT default everything to Food. "
        "2. TAX RATES: Assign taxRate: 0.08 for food/beverages (食料品, 惣菜) and taxRate: 0.10 for standard items (clothing, beauty, alcohol, sundries). "
        "For discount lines, set taxRate to null or 0.0 and amount to negative (e.g., -100). "
        "3. EXTRACTION: Transcribe item names and amounts accurately from the receipt image."
        "4.医療費（病院・調剤薬局の処方箋）や非課税品目（レジ袋・切手・商品券など）は tax_rate を 0.0 に設定してください。"
    )

    for attempt in range(max_retries):
        try:
            print(f"🔄 Receipt analysis attempt {attempt + 1} of {max_retries}...")
            
            response = client.models.generate_content(
                model="gemini-4-carbon",
                contents=[image_part, prompt],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ReceiptAnalysis
                )
            )
            
            if response and response.parsed is not None:
                # Convert Pydantic model to dict immediately
                if hasattr(response.parsed, 'model_dump'):
                    raw_dict = response.parsed.model_dump()
                elif hasattr(response.parsed, 'dict'):
                    raw_dict = response.parsed.dict()
                else:
                    raw_dict = dict(response.parsed)
                
                # Enforce Python math reconciliation on the dict
                cleaned_dict = validate_and_fix_receipt_totals(raw_dict)
                return cleaned_dict

        except Exception as e:
            print(f"⚠️ Attempt {attempt + 1} failed with error: {str(e)}")
            import traceback
            traceback.print_exc()
            time.sleep(2 ** attempt)

    raise RuntimeError("Failed to analyze receipt after multiple attempts.")

@app.route('/scan', methods=['POST'])
def scan_receipt():
    try:
        if 'receipt_image' not in request.files:
            return jsonify({"error": "No image uploaded"}), 400
            
        file = request.files['receipt_image']
        image_bytes = file.read()
        mime_type = file.content_type
        
        analysis_response = analyze_receipt_with_retry(image_bytes, mime_type)
        data = analysis_response.parsed
        
        return render_template('index.html', receipt=data)
        
    except Exception as e:
        print(f"❌ Error in scan_receipt: {str(e)}")
        return jsonify({"error": str(e)}), 500

@app.route('/api/analyze-receipt', methods=['POST'])
def analyze_receipt():
    if 'receipt_image' not in request.files:
        return jsonify({"success": False, "error": "No image file uploaded"}), 400
    
    file = request.files['receipt_image']
    image_bytes = file.read()
    mime_type = file.content_type

    try:
        # Returns the fully reconciled dictionary directly
        cleaned_data = analyze_receipt_with_retry(image_bytes, mime_type)
        
        return jsonify({
            "success": True, 
            "data": cleaned_data
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"success": False, "error": str(e)}), 500

def calculate_category_summary(expenses):
    """
    Aggregates category totals from item-level breakdowns within each receipt:
    - Iterates through the 'items' array of each receipt document.
    - Sums item-level amounts by category.
    - Tracks item counts for clean UI badge displays.
    """
    summary = {}
    
    for exp in expenses:
        items = exp.get('items', [])
        for item in items:
            cat = item.get('category') or item.get('カテゴリ') or 'その他'
            amount = float(item.get('amount', 0) or 0)
            
            if cat not in summary:
                summary[cat] = {
                    'amount': 0,
                    'count': 0
                }
                
            summary[cat]['amount'] += amount
            summary[cat]['count'] += 1
            
    return summary  
  
@app.route('/add_receipt', methods=['POST'])
@app.route('/api/save', methods=['POST'])  # フロントエンドがどちらを叩いても対応できるように両方設置
def add_receipt():
    try:
        # JSON または Form Data のどちらでも受け取れるようにする
        if request.is_json:
            req_data = request.json
            store_name = req_data.get('store_name', '店舗名未設定')
            raw_date = req_data.get('date', '')
            tax = int(req_data.get('tax', 0) or 0)
            items = req_data.get('items', [])
        else:
            store_name = request.form.get('store_name', '店舗名未設定').strip()
            raw_date = request.form.get('date', '')
            tax = int(request.form.get('tax', 0) or 0)
            
            names = request.form.getlist('item_name[]')
            amounts = request.form.getlist('item_amount[]') or request.form.getlist('item_price[]')
            categories = request.form.getlist('item_category[]')
            
            items = []
            for name, amount_str, category in zip(names, amounts, categories):
                if name and name.strip():
                    items.append({
                        'name': name.strip(),
                        'amount': int(amount_str) if amount_str else 0,
                        'category': category.strip() if category else '食費'
                    })

        date_str = standardize_date(raw_date)
        
        # 品目の合計計算
        items_total = sum(int(item.get('amount', 0) or 0) for item in items)
        total_amount = items_total

        # 🔍 重複チェック (Duplicate Check)
        existing_query = (
            db.collection('expenses')
            .where('date', '==', date_str)
            .where('store_name', '==', store_name)
            .where('total_amount', '==', int(total_amount))
            .limit(1)
            .stream()
        )
        
        if any(existing_query):
            return jsonify({
                'success': False,
                'duplicate': True,
                'error': f'【重複検知】{date_str} の「{store_name}」（¥{total_amount:,}）はすでに登録されています。'
            }), 409  # Conflict status

        # Firestore (expenses コレクション) に保存
        db.collection('expenses').add({
            'store_name': store_name,
            'date': date_str,
            'tax': tax,
            'total_amount': total_amount,
            'items': items,
            'created_at': firestore.SERVER_TIMESTAMP
        })
        
        # 1. Fetch all expenses from Firestore
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        updated_expenses = []
        for doc in docs:
            item = doc.to_dict()
            item['id'] = doc.id
            updated_expenses.append(item)
            
        # 2. Calculate category breakdown summary
        category_summary = calculate_category_summary(updated_expenses)
        
        # 3. Return JSON response
        return jsonify({
            'success': True,
            'expenses': updated_expenses,
            'category_summary': category_summary
        })
        
    except Exception as e:
        print(f"🔥 Save Error: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 💾 登録・保存 API (Firestore保存) ---
@app.route('/api/save', methods=['POST'])
def api_save():
    new_receipt = request.json
    if not new_receipt:
        return jsonify({'success': False, 'error': 'データがありません'}), 400
        
    raw_date = new_receipt.get('date', '')
    clean_date = standardize_date(raw_date)
    date_str = clean_date if clean_date else datetime.now().strftime('%Y-%m-%d')

    store_name = str(new_receipt.get('store_name', '')).strip()    
    items = new_receipt.get('items', [])
    
    # Calculate items total for reference/debugging
    items_total = sum(int(item.get('amount', 0) or 0) for item in items)
    
    # 🌟 Use Gemini's extracted total_amount (verbatim grand total including tax, discounts, etc.)
    # Fall back to items_total only if total_amount is missing or zero.
    extracted_total = int(new_receipt.get('total_amount', 0) or 0)
    total_amount = extracted_total if extracted_total > 0 else items_total
    
    tax = int(new_receipt.get('tax', 0) or 0)

    # 🌟 Verification logging to confirm exact saved totals in Cloud Run logs
    print(f"💾 [API SAVE] Store: {store_name} | Date: {date_str} | Grand Total: ¥{total_amount} | Items Sum: ¥{items_total} | Tax: ¥{tax}")

    try:
        # Firestore (expenses コレクション) に保存
        db.collection('expenses').add({
            'store_name': store_name,
            'date': date_str,
            'tax': tax,
            'total_amount': total_amount,
            'items': items,
            'created_at': firestore.SERVER_TIMESTAMP
        })
        
        # 1. Fetch all expenses from Firestore
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        updated_expenses = []
        for doc in docs:
            item = doc.to_dict()
            item['id'] = doc.id
            updated_expenses.append(item)
            
        # 2. Calculate category breakdown summary
        category_summary = calculate_category_summary(updated_expenses)
        
        # 3. Return JSON response
        return jsonify({
            'success': True,
            'expenses': updated_expenses,
            'category_summary': category_summary
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

@app.route('/api/expenses', methods=['GET'])
def api_get_expenses():
    try:
        docs = db.collection('expenses').stream()
        expenses_list = []
        for doc in docs:
            item = doc.to_dict()
            item['id'] = doc.id
            expenses_list.append(item)
        return jsonify({'success': True, 'expenses': expenses_list})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500
    
# --- 🗑️ 個別削除 API (FirestoreのドキュメントIDを使用) ---
@app.route('/api/delete', methods=['POST'])
def api_delete():
    req = request.json
    doc_id = req.get('id')  # フロントエンドから Firestore のドキュメントIDを受け取る想定
    
    if not doc_id:
        return jsonify({'success': False, 'error': '削除対象のIDが指定されていません'}), 400
        
    try:
        # Firestore上のドキュメントを直接削除
        db.collection('expenses').document(doc_id).delete()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 🗑️ 全削除 API ---
@app.route('/api/delete-all', methods=['POST'])
def api_delete_all():
    try:
        # 'expenses' コレクション内のすべてのドキュメントを取得して一括削除
        docs = db.collection('expenses').stream()
        batch = db.batch()
        count = 0
        for doc in docs:
            batch.delete(doc.reference)
            count += 1
            # Firestoreのバッチ制限（500件）対策として分割処理する場合もありますが、まずはシンプルに
        batch.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 📥 CSV エクスポート (マルチカテゴリ・Firestore対応版) ---
@app.route('/api/export-csv')
def export_csv():
    month = request.args.get('month', 'ALL')
    
    try:
        # Firestoreからデータを取得
        docs = db.collection('expenses').order_by('date', direction=firestore.Query.DESCENDING).stream()
        
        output = io.StringIO()
        writer = csv.writer(output)
        # ヘッダー行（品目単位やレシート単位など、お好みに合わせて調整可能）
        writer.writerow(['日付', '店舗名', '品目名', 'カテゴリ', '金額 (¥)', '消費税 (¥)', '合計金額 (¥)'])
        
        for doc in docs:
            item_data = doc.to_dict()
            date = item_data.get('date', '')
            
            # 月指定フィルター
            if month != 'ALL' and not date.startswith(month):
                continue
                
            store_name = item_data.get('store_name', '')
            tax = item_data.get('tax', 0)
            total_amount = item_data.get('total_amount', 0)
            items = item_data.get('items', [])
            
            # レシート内の各品目行をCSVに出力する場合
            if items:
                for itm in items:
                    writer.writerow([
                        date,
                        store_name,
                        itm.get('name', ''),
                        itm.get('category', ''),
                        itm.get('amount', 0),
                        tax,
                        total_amount
                    ])
            else:
                # 品目がない場合のフォールバック
                writer.writerow([date, store_name, '-', '-', 0, tax, total_amount])
                
        return Response(
            output.getvalue(),
            mimetype="text/csv",
            headers={"Content-Disposition": f"attachment;filename=expenses_{month}.csv"}
        )
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# --- 📱 PWA用ファイルの明示的ルーティング ---
@app.route('/manifest.json')
def serve_manifest():
    return app.send_static_file('manifest.json')

@app.route('/sw.js')
def serve_sw():
    return app.send_static_file('sw.js')

# --- 🚀 サーバー起動 (Cloud RunのPORT環境変数に対応) ---
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 8080)))
