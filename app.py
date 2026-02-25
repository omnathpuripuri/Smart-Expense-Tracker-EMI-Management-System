import re
from flask import Flask, request, redirect, session, send_from_directory, jsonify
from flask_pymongo import PyMongo
from bson.objectid import ObjectId
from datetime import date, datetime
import bcrypt
import calendar
from flask import Flask, session
from flask_session import Session
import os
from werkzeug.utils import secure_filename
from PIL import Image
import pytesseract
import pickle
import cv2
import numpy as np
from rapidfuzz import process as rprocess, fuzz
from flask_cors import CORS
import re
from flask import Flask, request, redirect, session, send_from_directory, jsonify
from flask_pymongo import PyMongo
from bson.objectid import ObjectId
from datetime import date, datetime
import bcrypt
import calendar
from flask import Flask, session
from flask_session import Session
import os
from werkzeug.utils import secure_filename
from PIL import Image
import pytesseract
import pickle
import cv2
import numpy as np
from rapidfuzz import process as rprocess, fuzz
from flask_cors import CORS
from io import BytesIO
from reportlab.lib.pagesizes import A4
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas
from flask import make_response




app = Flask(__name__)   

CORS(app, supports_credentials=True) # 1️⃣ Create app
app.secret_key = "your_secret_key"    # 2️⃣ Set secret key

# 3️⃣ Configure server-side sessions
app.config["SESSION_TYPE"] = "filesystem"
app.config["SESSION_PERMANENT"] = False
app.config["SESSION_USE_SIGNER"] = True
Session(app) 

# MongoDB connection
app.config["MONGO_URI"] = "mongodb://localhost:27017/tracker"
mongo = PyMongo(app)
accounts = mongo.db.accounts
transactions = mongo.db.transactions
reminders = mongo.db.reminders
slips = mongo.db.slips
dataset = mongo.db.dataset
emi_collection = mongo.db.EMI

UPLOAD_FOLDER = "uploads"
app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# ----------------------------------------------------
# 📌 HELPER FUNCTIONS
# ----------------------------------------------------

# Note: The original basic extract_text_from_image is kept but no longer used in /upload-bill.
def extract_text_from_image(filepath):
    # Read image using OpenCV
    image = cv2.imread(filepath)
    # Convert to grayscale
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    # Denoise and sharpen text
    gray = cv2.bilateralFilter(gray, 9, 75, 75)
    gray = cv2.adaptiveThreshold(
        gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY, 31, 2
    )
    # OCR
    text = pytesseract.image_to_string(gray, lang="eng")
    # Split lines and clean
    lines = [line.strip() for line in text.split("\n") if line.strip()]
    return lines

# ----------------------------------------------------
# 📌 FINAL: fix_ocr_text Function (for Descriptions)
# ----------------------------------------------------

OCR_FIXES = {
    # 0/O/Q: The aggressive 6, 8, 9 -> 0 is handled below for consistency
    "0": ["O", "o", "Q"], 
    # 1/I/l
    "1": ["I", "l", "|"],
    # 5/S
    "5": ["S"], 
    # A/4, G/6, Z/2, B/8 (Less common but good to have)
    "4": ["A"],
    "6": ["G"],
    "8": ["B"],
    ".": [",", "·"]
}

def fix_ocr_text(s):
    """Clean up common OCR errors and strange characters, prioritizing '0' fix."""
    s = s.strip()
    s = s.replace("₹", "").replace("rs", "").replace("Rs", "")
    
    # --- CRITICAL FIX: Direct replacement for '0' misreads in non-amount fields ---
    # This ensures descriptions like 'C0FFEE' or 'FRE5H' are fixed.
    s = s.replace("Ø", "0") 
    s = s.replace("O", "0")
    s = s.replace("o", "0")
    s = s.replace("Q", "0")

    # General Numeric/Alpha correction
    for correct, wrongs in OCR_FIXES.items():
        for w in wrongs:
            s = s.replace(w, correct)
    
    # Convert common word misreads
    s = s.replace("RN", "M")
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"[^\w\s\.,-]", "", s)
    return s.strip()
def preprocess_image_for_ocr(path):
    img = cv2.imread(path)
    if img is None:
        raise FileNotFoundError(path)
    # convert to grayscale
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    # resize for small receipts
    h, w = gray.shape
    scale = 1.5 if w < 1200 else 1.0
    if scale != 1.0:
        gray = cv2.resize(gray, (int(w*scale), int(h*scale)), interpolation=cv2.INTER_LINEAR)
    # denoise
    gray = cv2.bilateralFilter(gray, 9, 75, 75)
    # adaptive threshold for variable lighting
    gray = cv2.adaptiveThreshold(gray,255,cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 9)
    return gray

def ocr_data_rows(path):
    """Return list of rows where each row is list of (word_text, x, y, w, h)."""
    img = preprocess_image_for_ocr(path)
    # get detailed data
    data = pytesseract.image_to_data(img, output_type=pytesseract.Output.DICT, config='--oem 3 --psm 6')
    rows = {}
    n = len(data['text'])
    for i in range(n):
        txt = data['text'][i]
        if not txt or txt.strip() == "":
            continue
        # group by line_num + block_num to be more robust
        block = (data['block_num'][i], data['par_num'][i], data['line_num'][i])
        x = int(data['left'][i]); y = int(data['top'][i])
        w = int(data['width'][i]); h = int(data['height'][i])
        rows.setdefault(block, []).append({"text": txt, "x": x, "y": y, "w": w, "h": h})
    # convert to list and sort blocks top->bottom
    block_list = []
    for block_key, words in rows.items():
        # compute block top for sorting
        top = min(wd['y'] for wd in words)
        block_list.append((top, words))
    block_list.sort(key=lambda x: x[0])
    # for each block, sort words left->right
    ordered_rows = []
    for _, words in block_list:
        words_sorted = sorted(words, key=lambda wd: wd['x'])
        ordered_rows.append(words_sorted)
    return ordered_rows

# ----------------------------------------------------
# 📌 FINAL STABLE PARSING FUNCTION (No Aggressive Full-String Zero Swap)
# ----------------------------------------------------

def parse_rows_to_items(rows):
    """
    Final robust version. Searches for the numeric amount, corrects common
    decimal-place OCR errors, and relies on final rounding for precision.
    """
    parsed = []
    
    EXCLUSION_WORDS = {"category", "expense", "description", "amount", "due", "date", 
                       "list", "sample", "time", "total"} 

    # Regex for a strong number pattern (allowing decimals and commas)
    number_re_strong = re.compile(r"^-?[\d,]*\.?\d+$") 
    
    for words in rows:
        if len(words) < 2:
            continue
            
        full_line = " ".join(w['text'] for w in words)
        # Apply the fix_ocr_text to each word token for DESCRIPTION cleanup
        texts = [fix_ocr_text(w['text']) for w in words]
        
        numeric_idx = None
        numeric_val = None
        
        # 1. Collect all numeric candidates from the right side (last 5 tokens)
        numeric_candidates = []
        start_index = max(0, len(texts) - 5) 
        
        for idx in range(len(texts) - 1, start_index - 1, -1):
            # IMPORTANT: Use the RAW text from the word dict for the amount
            t = words[idx]['text'] 
            
            # Strip non-numeric/punctuation for a clean number string
            t_cleaned = re.sub(r"[^\d\.,\-]", "", t)
            
            if not t_cleaned: 
                continue

            if number_re_strong.match(t_cleaned):
                
                # --- CRITICAL FIX 1: Aggressive correction of leading garbage (64.25 -> 4.25) ---
                if '.' in t_cleaned:
                    integer_part = t_cleaned.split('.')[0]
                    # If the integer part has 3 digits (e.g., 642) and the first is a known misread (6/8/9), strip it.
                    # Or if it has 2 digits (e.g., 64) and the OCR is misreading the leading '0'
                    if len(integer_part) >= 2 and integer_part[0] in ('6', '8', '9'):
                         # We are assuming a single misread digit was prepended.
                         t_cleaned = t_cleaned[1:] 
                         
                # --- CRITICAL FIX 2: Correcting decimal noise (e.g., '100.06' -> '100.00') ---
                if '.' in t_cleaned:
                    parts = t_cleaned.split('.')
                    if len(parts) == 2:
                        # Apply zero-correction ONLY to the decimal part
                        decimal_part = parts[1]
                        # Correct '6', '8', '9' to '0' in the decimal part only
                        decimal_part = decimal_part.replace('6', '0').replace('8', '0').replace('9', '0')
                        t_cleaned = parts[0] + '.' + decimal_part
                
                # --- CRITICAL FIX 3: Handling 160.00 -> 100.00 (large round numbers) ---
                try:
                    val = float(t_cleaned.replace(",", ""))
                    # If the number is large and ends in a misread zero (160.00 or 199.00)
                    if abs(val) > 50 and int(val) % 10 != 0:
                        # For simple round numbers (100, 50, 20)
                        if t_cleaned.split('.')[0][-1] in ('6', '8', '9'):
                            # Replace the last integer digit with 0 (e.g., 160 -> 100)
                            integer_part = t_cleaned.split('.')[0]
                            t_cleaned = integer_part[:-1] + '0' + ('.' + t_cleaned.split('.')[1] if '.' in t_cleaned else '')

                    val = float(t_cleaned.replace(",", "")) # Recalculate val

                    # Use a low minimum threshold to catch even small amounts
                    if abs(val) >= 0.5: 
                        numeric_candidates.append({'val': val, 'idx': idx})
                except ValueError:
                    continue
        
        # 2. Select the BEST candidate
        if numeric_candidates:
            numeric_candidates.sort(key=lambda x: (-x['idx'], -abs(x['val'])))
            best_candidate = numeric_candidates[0]
            numeric_val = best_candidate['val']
            numeric_idx = best_candidate['idx']
        
        # 3. Validation and Skip Logic
        if numeric_val is None or numeric_idx is None or numeric_idx < 1:
            continue
            
        # 4. Define the item name (use the fixed texts from earlier)
        item_tokens = texts[:numeric_idx]
        raw_item_name = " ".join(item_tokens).strip()

        # 5. Minimal Filtering
        item_name_parts = []
        is_category_tag = True
        for word in raw_item_name.split():
            if is_category_tag and word.lower() in EXCLUSION_WORDS:
                continue
            else:
                is_category_tag = False
                item_name_parts.append(word)
            
        item_name = " ".join(item_name_parts).strip()
        item_name = re.sub(r"\s{2,}", " ", item_name).strip(" -:,.")
        
        if not item_name or item_name.lower() in ("description amount", "description", "amount"):
            continue
        
        # 7. CRITICAL FIX: Convert to negative expense and apply **CURRENCY ROUNDING**
        final_amount = -round(abs(numeric_val), 2)


        # 8. JUNK ENTRY FILTER
        if abs(final_amount) > 1000 and len(item_name.split()) < 3:
            continue

        parsed.append({"item": item_name, "amount": final_amount, "raw_line": full_line})
        
    return parsed
    
def find_best_dataset_match(dataset_collection, item_name, score_cutoff=85):
    """Checks the MongoDB dataset for a fuzzy match."""
    # load keys from dataset (you can cache this in memory for speed)
    all_docs = list(dataset_collection.find({}, {"item":1, "category":1}))
    choices = [doc['item'] for doc in all_docs]
    if not choices:
        return None
    # rapidfuzz extractOne
    best = rprocess.extractOne(item_name, choices, scorer=fuzz.WRatio)
    if best and best[1] >= score_cutoff:
        # find the doc
        matched_item = best[0]
        doc = dataset_collection.find_one({"item": matched_item})
        return doc
    return None

# ====================================================
# 🚀 NEW: SMART CATEGORIZATION LOGIC
# ====================================================

# Simple keyword rules for immediate categorization
KEYWORD_RULES = {
    "TRANSPORT": ["uber", "ola", "metro", "bus ticket", "gas station", "petrol", "cab", "fuel", "parking", "toll"],
    "FOOD": ["starbucks", "cafe", "restaurant", "swiggy", "zomato", "grocer", "supermarket", "bakery", "dining", "takeout", "kirana"],
    "BILLS": ["electricity", "internet", "phone bill", "water company", "emi", "tax", "fee", "service charge"],
    "RENT": ["rent", "lease payment", "security deposit"],
    "UTILITIES": ["gas bill", "sewage", "trash collection", "home maintenance", "wi-fi", "maintenance fee"],
    "ENTERTAINMENT": ["netflix", "amazon prime", "cinema", "movie ticket", "spotify", "ticketmaster", "concert", "gaming", "books", "magazine"],
    "WITHDRAWAL": ["atm withdrawal", "cash withdrawal"],
    "SHOPPING": ["amazon", "flipkart", "myntra", "store", "mall", "general merchandise", "online purchase"],
    "CLOTHING": ["zara", "h&m", "retail fashion", "shoes", "apparel", "tailor", "dry cleaner"],
    "ELECTRONICS": ["apple store", "samsung", "gadget", "laptop", "phone accessory", "power bank", "repair shop"],
    "HEALTH": ["pharmacy", "doctor", "hospital", "gym", "medication", "therapy", "checkup"],
    "EDUCATION": ["school fee", "tuition", "course", "textbook", "online learning", "stationery"],
    "INSURANCE": ["life insurance", "health policy", "vehicle insurance", "premium payment"],
    "GIFTS": ["gift wrap", "birthday present", "charity", "donation"],
    "SUBSCRIPTIONS": ["adobe", "microsoft 365", "newspaper subscription", "software license"],
    "OTHER": ["miscellaneous", "unknown", "bank fee", "pet supplies", "haircut"]
}

def get_smart_category(description):
    """
    Applies a three-tier categorization logic:
    1. Keyword Rules (Immediate, high-confidence matches)
    2. Exact Dataset Match (Learned perfect matches)
    3. Fuzzy Dataset Match (Learned similar matches)
    """
    description_lower = description.lower().strip()
    
    # 1. Keyword Rules
    for category, keywords in KEYWORD_RULES.items():
        if any(kw in description_lower for kw in keywords):
            # Insert the keyword into dataset to reinforce future matching
            dataset.update_one(
                {"item": description_lower}, 
                {"$set": {"category": category}}, 
                upsert=True
            )
            return category
    
    # 2. Exact/Strong Dataset Match
    record = dataset.find_one({"item": {"$regex": f"^{re.escape(description_lower)}$", "$options": "i"}})
    if record:
        return record['category']
        
    # 3. Fuzzy Dataset Match
    best_match_doc = find_best_dataset_match(dataset, description_lower)
    if best_match_doc:
        matched_category = best_match_doc['category']
        # Also, insert the new description with the matched category for future direct matching
        dataset.update_one(
            {"item": description_lower}, 
            {"$set": {"category": matched_category}}, 
            upsert=True
        )
        return matched_category
        
    return "other"
    
# ----------------------------------------------------
# 📌 ROUTES
# ----------------------------------------------------


@app.route("/")
def home():
    return send_from_directory(".", "tracker.html")

@app.route("/tracker2.html")
def tracker2():
    return send_from_directory(".", "tracker2.html")

@app.route("/tracker3.html")
def tracker3():
    return send_from_directory(".", "tracker3.html")

@app.route("/tracker4.html")
def tracker4():
    return send_from_directory(".", "tracker4.html")
@app.route("/tracker5.html")
def tracker5():
    return send_from_directory(".", "tracker5.html")


# ---------- Signup ----------
@app.route("/signup", methods=["POST"])
def signup():
    name = request.form.get("name")
    email = request.form.get("email")
    phone = request.form.get("phone")
    password = request.form.get("password")

    if not re.match(r"[^@]+@[^@]+\.[^@]+", email):
        return "❌ Invalid email format."
    if not re.fullmatch(r"\d{10}", phone):
        return "❌ Phone number must be 10 digits."
    if (len(password) < 8 or not any(c.isupper() for c in password) or
        not any(c.isdigit() for c in password) or not any(c in "!@#$%^&*()" for c in password)):
        return "❌ Weak password. Must be 8+ chars, 1 uppercase, 1 number, 1 special char."
    if accounts.find_one({"email": email}) or accounts.find_one({"phone": phone}):
        return "⚠️ Email or phone already registered."

    hashed_pw = bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt())
    result = accounts.insert_one({
        "name": name,
        "email": email,
        "phone": phone,
        "password": hashed_pw,
        "monthly_income": 0,
        "monthly_expense": 0,
        "target": 0,
        "savings": 0,
        "balance": 0
    })

    # Automatically log in the user after signup
    session["user"] = str(result.inserted_id)

    return f"✅ Account created! Welcome {name}!"


# ---------- Login ----------
@app.route("/login", methods=["POST"])
def login():
    email = request.form.get("email")
    password = request.form.get("password")
    user = accounts.find_one({"email": email})
    if user and bcrypt.checkpw(password.encode("utf-8"), user["password"]):
        session["user"] = str(user["_id"])
        return f"✅ Welcome {user['name']}!"
    return "❌ Invalid email or password."


# ---------- Logout ----------
@app.route("/logout")
def logout():
    session.pop("user", None)
    return "✅ Logged out successfully. <a href='/'>Go Home</a>"


# ---------- Dashboard data ----------
# ---------- Dashboard data ----------
@app.route("/user-data")
def user_data():
    if "user" not in session:
        return jsonify({"error": "Not logged in"}), 401

    user = accounts.find_one({"_id": ObjectId(session["user"])})
    if not user:
        return jsonify({"error": "User not found"}), 404

    today = date.today()
    month_start = today.replace(day=1)
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1])

    user_tx = list(transactions.find({
        "user_id": str(user["_id"]),
        "date": {"$gte": month_start.isoformat(), "$lte": month_end.isoformat()}
    }))

    user_reminders = list(reminders.find({
        "user_id": str(user["_id"]),
        "date": {"$gte": month_start.isoformat(), "$lte": month_end.isoformat()}
    }))

    monthly_expense = sum(tx["amount"] for tx in user_tx if tx["amount"] < 0)
    savings = user.get("monthly_income", 0) - abs(monthly_expense)
    balance = user.get("target", 0) - abs(monthly_expense)

    return jsonify({
        "name": user["name"],
        "email": user.get("email"),      # <--- ADDED EMAIL
        "phone": user.get("phone"),      # <--- ADDED PHONE
        "profile_pic": user.get("profile_pic", "https://via.placeholder.com/50"),
        "monthly_income": user.get("monthly_income", 0),
        "monthly_expense": abs(monthly_expense),
        "target": user.get("target", 0),
        "savings": savings,
        "balance": balance,
        "transactions": user_tx,
        "reminders": user_reminders
    })

# ---------- Add income ----------
@app.route("/add-income", methods=["POST"])
def add_income():
    if "user" not in session:
        return jsonify({"error": "Not logged in"}), 401
    try:
        amount = float(request.form.get("amount", 0))
    except ValueError:
        return "❌ Invalid amount.", 400
    accounts.update_one({"_id": ObjectId(session["user"])}, {"$set": {"monthly_income": amount}})
    return "✅ Monthly income updated!"


# ---------- Add expense (UPDATED to use Smart Categorization) ----------
@app.route("/add-expense", methods=["POST"])
def add_expense():
    if "user" not in session:
        return jsonify({"error": "Login required"}), 401

    user_id = ObjectId(session["user"])
    data = request.get_json()
    if not data:
        return jsonify({"error": "Invalid JSON"}), 400

    date_str = data.get("date")
    description = data.get("description", "Manual Expense")
    
    # NEW: Smart Categorization
    category = data.get("category")
    if not category or category.lower() == "uncategorized":
        category = get_smart_category(description)
        
    try:
        amount = float(data.get("amount", 0))
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid amount"}), 400

    # Store negative expense
    transactions.insert_one({
        "user_id": str(user_id),
        "date": date_str,
        "description": description,
        "category": category,
        "amount": -abs(amount)
    })
    
    # Recalculate monthly expense and savings
    today = date.today()
    month_start = today.replace(day=1).isoformat()
    month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1]).isoformat()

    txs = list(transactions.find({
        "user_id": str(user_id),
        "date": {"$gte": month_start, "$lte": month_end}
    }))

    monthly_expense = sum(tx["amount"] for tx in txs if tx["amount"] < 0)
    user = accounts.find_one({"_id": user_id})
    savings = user.get("monthly_income", 0) - abs(monthly_expense)

    accounts.update_one({"_id": user_id}, {"$set": {"monthly_expense": abs(monthly_expense), "savings": savings}})

    return jsonify({"success": True, "category": category, "monthly_expense": abs(monthly_expense), "savings": savings})


# ---------- End-of-month slip ----------
@app.route("/end-month", methods=["POST"])
def end_month():
    if "user" not in session:
        return "❌ Login required", 401

    user_id = str(session["user"])
    user = accounts.find_one({"_id": ObjectId(user_id)})

    today = date.today()
    slip = {
        "user_id": user_id,
        "month": today.month,
        "year": today.year,
        "income": user.get("monthly_income", 0),
        "expense": user.get("monthly_expense", 0),
        "target": user.get("target", 0),
        "savings": user.get("monthly_income", 0) - user.get("monthly_expense", 0)
    }
    slips.insert_one(slip)

    # Reset monthly values
    accounts.update_one({"_id": ObjectId(user_id)}, {"$set": {
        "monthly_income": 0,
        "monthly_expense": 0,
        "target": 0,
        "savings": 0
    }})

    return jsonify({"message": "✅ Month ended, slip created!"})


@app.route("/download-slip/<int:month>/<int:year>")
def download_slip(month, year):
    if "user" not in session:
        return "❌ Login required", 401

    user_id = str(session["user"])
    slip = slips.find_one({"user_id": user_id, "month": month, "year": year})

    if not slip:
        return "❌ No slip found for this month!", 404

    # Create a PDF in memory
    buffer = BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=letter)
    pdf.setTitle("Monthly Slip")

    pdf.drawString(200, 750, "📄 Monthly Slip Report")
    pdf.line(180, 745, 420, 745)
    pdf.drawString(100, 700, f"Month: {slip['month']} / {slip['year']}")
    pdf.drawString(100, 670, f"Income: ₹{slip['income']}")
    pdf.drawString(100, 640, f"Expense: ₹{slip['expense']}")
    pdf.drawString(100, 610, f"Target: ₹{slip['target']}")
    pdf.drawString(100, 580, f"Savings: ₹{slip['savings']}")

    pdf.save()
    buffer.seek(0)

    # Return downloadable PDF
    response = make_response(buffer.read())
    response.headers['Content-Type'] = 'application/pdf'
    response.headers['Content-Disposition'] = f'attachment; filename=slip_{month}_{year}.pdf'
    return response


# ---------- Update income ----------
@app.route("/update-income", methods=["POST"])
def update_income():
    if "user" not in session:
        return jsonify({"error":"Not logged in"}), 401
    data = request.get_json()
    income = float(data.get("income", 0))
    user_id = ObjectId(session["user"])
    
    # Fetch existing monthly expense
    user = accounts.find_one({"_id": user_id})
    expense = user.get("monthly_expense", 0)
    savings = income - expense

    accounts.update_one({"_id": user_id}, {"$set": {"monthly_income": income, "savings": savings}})
    return jsonify({"success": True, "savings": savings})

# Update reminders (already exist, just ensure stored as dict)
@app.route("/update-reminders", methods=["POST"])
def update_reminders():
    if "user" not in session:
        return jsonify({"error": "Not logged in"}), 401
    data = request.get_json()
    reminders_data = data.get("reminders", {})
    accounts.update_one({"_id": ObjectId(session["user"])}, {"$set": {"reminders": reminders_data}})
    return jsonify({"success": True, "reminders": reminders_data})


# ---------- Update target ----------
@app.route("/update-target", methods=["POST"])
def update_target():
    if "user" not in session:
        return jsonify({"error": "Not logged in"}), 401
    data = request.get_json()
    try:
        target = float(data.get("target", 0))
    except ValueError:
        return jsonify({"error": "Invalid target"}), 400
    accounts.update_one({"_id": ObjectId(session["user"])}, {"$set": {"target": target}})
    return jsonify({"message": "✅ Target updated!"})


# ---------- Upload bill (UPDATED to use Smart Categorization) ----------
@app.route("/upload-bill", methods=["POST"])
def upload_bill():
    try:
        if "user" not in session:
            return jsonify({"error": "Not logged in"}), 401

        if "bill" not in request.files:
            return jsonify({"error": "No file uploaded"}), 400

        file = request.files["bill"]
        filename = secure_filename(file.filename)
        filepath = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        file.save(filepath)

        # --- Extract + parse ---
        rows = ocr_data_rows(filepath) 
        parsed_items = parse_rows_to_items(rows)
        print("✅ Parsed items (Robust):", parsed_items)

        user_id = str(session["user"])
        response_items = []
        total_amount = 0

        today = datetime.now()
        
        for it in parsed_items:
            item_name = it['item'].lower()
            item_amount = it['amount'] # Already negative from parse_rows_to_items
            
            # --- Categorization Logic using the new smart helper ---
            category = get_smart_category(item_name)
                
            # If the category is still Uncategorized after all smart rules, 
            # we don't need to explicitly add it to the dataset here, as the 
            # get_smart_category function already tries to upsert based on Keyword/Fuzzy matches.
            # However, we can ensure the transaction is recorded.

            # 2. Insert transaction
            transactions.insert_one({
                "user_id": user_id,
                "description": it["item"], # Keep original capitalization for display
                "amount": item_amount,
                "category": category,
                "date": today.isoformat()
            })

            # 3. Prepare response and total
            response_items.append({
                "item": it["item"],
                "amount": abs(item_amount), # Send positive value for display
                "category": category
            })
            total_amount += abs(item_amount)
            
        # 4. Update user's monthly expense and savings
        month_start = today.replace(day=1).isoformat()
        month_end = today.replace(day=calendar.monthrange(today.year, today.month)[1]).isoformat()

        txs = list(transactions.find({
            "user_id": user_id,
            "date": {"$gte": month_start, "$lte": month_end}
        }))

        monthly_expense = sum(tx["amount"] for tx in txs if tx["amount"] < 0)
        user = accounts.find_one({"_id": ObjectId(user_id)})
        savings = user.get("monthly_income", 0) - abs(monthly_expense)

        accounts.update_one({"_id": ObjectId(user_id)}, {"$set": {"monthly_expense": abs(monthly_expense), "savings": savings}})


        return jsonify({
            "success": True,
            "items": response_items,
            "total_amount": total_amount,
            "new_monthly_expense": abs(monthly_expense),
            "new_savings": savings
        })

    except Exception as e:
        import traceback
        traceback.print_exc()
        return jsonify({"error": str(e)}), 500
@app.route('/api/emi/save', methods=['POST'])
def save_emi():
    try:
        emi_data = request.get_json()
        if not emi_data:
            return jsonify({"error": "No data received"}), 400

        # Add timestamp
        emi_data['createdAt'] = datetime.utcnow()

        # Save to MongoDB
        result = emi_collection.insert_one(emi_data)

        # Return JSON response similar to /upload-bill
        return jsonify({
            "success": True,
            "id": str(result.inserted_id),
            "data": emi_data
        }), 201

    except Exception as e:
        print("Error saving EMI:", e)
        return jsonify({"error": str(e)}), 500
    # --- FLASK ENDPOINT 2 (Example Logic) ---

    return jsonify({"success": True, "emis": emi_status_list})
@app.route("/emi-data")
def emi_data():
    if "user" not in session:
        return jsonify({"error": "Not logged in"}), 401

    # Get the logged-in user's data from session
    user = accounts.find_one({"_id": ObjectId(session["user"])})
    if not user:
        return jsonify({"error": "User not found"}), 404

    user_email = user.get("email")
    user_phone = user.get("phone")

    # 🔍 Find EMI records for this user (by email or phone)
    user_emis = list(emi_collection.find({
        "$or": [
            {"session_email": user_email},
            {"session_phone": user_phone}
        ]
    }))

    # 🧹 Convert ObjectIds and datetimes to strings for JSON serialization
    for e in user_emis:
        e["_id"] = str(e["_id"])
        e["createdAt"] = (
            e.get("createdAt").isoformat() if isinstance(e.get("createdAt"), datetime) else str(e.get("createdAt", ""))
        )
        e["due_date"] = str(e.get("due_date", ""))

    return jsonify({
        "email": user_email,
        "phone": user_phone,
        "emi_list": user_emis
    })
        
@app.route("/emi-details/<emi_id>")
def emi_details(emi_id):
    try:
        emi = emi_collection.find_one({"_id": ObjectId(emi_id)})
        if not emi:
            return jsonify({"error": "EMI not found"}), 404

        # Extract EMI info
        amount = emi.get("amount", 0)
        months = emi.get("loanTenureMonths", 12)
        start_date = emi.get("createdAt", datetime.utcnow())

        if isinstance(start_date, str):
            start_date = datetime.fromisoformat(start_date.replace("Z", ""))

        # Generate schedule
        schedule = []
        for i in range(months):
            due_month = start_date.month + i
            year = start_date.year + (due_month - 1) // 12
            month = ((due_month - 1) % 12) + 1
            day = min(start_date.day, calendar.monthrange(year, month)[1])
            due_date = datetime(year, month, day)

            status = "Paid" if emi.get("paid_months", []) and i in emi["paid_months"] else "Pending"

            schedule.append({
                "month": i ,
                "due_date": due_date.strftime("%Y-%m-%d"),
                "status": status,
                "amount": amount
            })

        # Determine next due EMI
        today = datetime.utcnow().date()
        next_due = next((e for e in schedule if datetime.fromisoformat(e["due_date"]).date() >= today and e["status"] == "Pending"), None)

        return jsonify({
            "emi_id": str(emi["_id"]),
            "name": emi["name"],
            "loanAmount": emi.get("loanAmount"),
            "totalPayment": emi.get("totalPayment"),
            "totalInterestPaid": emi.get("totalInterestPaid"),
            "monthlyEMI": amount,
            "loanTenureMonths": months,
            "next_due": next_due,
            "schedule": schedule
        })

    except Exception as e:
        print("EMI details error:", e)
        return jsonify({"error": "Something went wrong"}), 500
@app.route("/pay-emi/<emi_id>/<int:month>", methods=["POST"])
def pay_emi(emi_id, month):
    try:
        emi = emi_collection.find_one({"_id": ObjectId(emi_id)})
        if not emi:
            return jsonify({"error": "EMI not found"}), 404

        # Ensure paid_months exists
        if "paid_months" not in emi:
            emi["paid_months"] = []

        if month in emi["paid_months"]:
            return jsonify({"message": f"Month {month} already paid!"})

        # Mark month as paid
        emi["paid_months"].append(month)
        emi_collection.update_one(
            {"_id": emi["_id"]},
            {"$set": {"paid_months": emi["paid_months"]}}
        )

        # Find user
        user = accounts.find_one({
            "$or": [
                {"email": emi.get("session_email")},
                {"phone": emi.get("session_phone")}
            ]
        })
        if not user:
            return jsonify({"error": "User not found for this EMI"}), 404

        # Insert transaction
        transaction_data = {
            "user_id": str(user["_id"]),
            "description": f"{emi.get('name', 'EMI Payment')} - Month {month}",
            "amount": -abs(float(emi.get("amount", 0))),
            "category": "EMI Payment",
            "date": datetime.utcnow().isoformat()
        }
        transactions.insert_one(transaction_data)

        return jsonify({
            "message": f"✅ EMI for Month {month} marked as Paid and transaction added.",
            "transaction": transaction_data
        })

    except Exception as e:
        print("Pay EMI error:", e)
        return jsonify({"error": str(e)}), 500
@app.route("/add-emi", methods=["POST"])
def add_emi():
    try:
        data = request.get_json()

        required = ["name", "amount", "loanAmount", "annualInterestRate", "loanTenureMonths", "session_email", "session_phone"]
        if not all(k in data for k in required):
            return jsonify({"error": "Missing required fields"}), 400

        data["createdAt"] = datetime.utcnow()
        data["paid_months"] = []  # initialize empty paid months

        emi_collection.insert_one(data)
        return jsonify({"message": "✅ EMI plan saved successfully!"})
    except Exception as e:
        print("Add EMI error:", e)
        return jsonify({"error": "Something went wrong while saving EMI"}), 500
if __name__ == "__main__":
    app.run(debug=True)