import os
import re
import uuid
import io
import secrets
import calendar
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps
from flask import (Flask, render_template, request, redirect,
                   url_for, session, flash, g, abort, jsonify, send_file)
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
# Random key on every start: old login cookies stop working after a restart,
# so the login page always comes first.
app.secret_key = os.urandom(24)
DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zoo.db")

# ---------------- Indian time (IST = UTC+05:30, no daylight saving) ----------------
IST = timezone(timedelta(hours=5, minutes=30))


def now_ist():
    return datetime.now(IST)


def parse_time(v):
    """Accepts 'HH:MM' or 'HH:MM:SS' (24h). Returns datetime or None."""
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(str(v).strip(), fmt)
        except ValueError:
            pass
    return None


def fmt_time(v):
    """'15:30' -> '3:30 PM'"""
    t = parse_time(v) if v else None
    return t.strftime("%I:%M %p").lstrip("0") if t else (v or "—")


def fmt_date(v):
    """'2026-10-14' -> 'Wed, 14 Oct 2026'"""
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").strftime("%a, %d %b %Y")
    except ValueError:
        return v or "—"


app.add_template_filter(fmt_time, "ftime")
app.add_template_filter(fmt_date, "fdate")


def human_age(birth, today):
    """'2026-09-20' -> '19 days' / '4 months' / '3 yrs'"""
    try:
        b = datetime.strptime(birth, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    days = (today - b).days
    if days < 0:
        return None
    months = (today.year - b.year) * 12 + today.month - b.month - (1 if today.day < b.day else 0)
    if days == 0:
        return "Born today"
    if days < 60:
        return f"{days} day" + ("" if days == 1 else "s")
    if months < 24:
        return f"{months} months"
    return f"{months // 12} yrs"


def age_in_years(birth, today):
    """Whole years between a 'YYYY-MM-DD' birth date and today."""
    b = datetime.strptime(birth, "%Y-%m-%d").date()
    return max(today.year - b.year - (1 if (today.month, today.day) < (b.month, b.day) else 0), 0)


# Ticket prices in rupees - change them here and the whole app follows.
TICKET_PRICES = {"Adult": 200, "Child": 100, "Senior": 100, "Student": 150}


def fix_age(module, data):
    """Animals: Age is worked out from the Birth Date, so the two can't disagree.
       Tickets: Price always comes from the Ticket Type."""
    if module == "tickets" and data.get("ticket_type") in TICKET_PRICES:
        data["price"] = str(TICKET_PRICES[data["ticket_type"]])
    if module == "animals" and data.get("birth_date"):
        try:
            data["age"] = str(age_in_years(data["birth_date"], now_ist().date()))
        except ValueError:
            pass


# ---------------- Feeding rules ----------------
DEFAULT_STAFF_PASSWORD = "staff123"      # given to auto-created zookeeper logins
GROUPS = ["Veg", "Non-Veg", "Both"]
ZOO_UPI_ID, ZOO_PAYEE = "digitalzoo@upi", "Digital Zoo"        # shown on the online payment QR page
EXPENSE_CATEGORIES = ["Food", "Medicine", "Maintenance", "Utilities", "Enclosure Upkeep", "Cleaning",
                      "Inventory & Supplies", "Transport", "Insurance & Licences", "Marketing", "Other"]
# how each ticket was paid: Online (website), Cash or UPI (at the counter / entrance)
PAY_SQL = "COALESCE(pay_mode, CASE WHEN booking_id IS NOT NULL THEN 'Online' ELSE 'Cash' END)"
STAFF_LOGIN_ROLES = ("Zookeeper", "Veterinarian", "Maintenance", "Ticket Counter")  # get their own login

# Animal categories. Domestic animals (farm animals, pets and domestic birds) are kept apart from wild ones.
CATEGORIES = ["Wild", "Domestic"]
KINDS = ["Animal", "Bird"]               # inside each category: animals and birds are listed apart
BIRD_WORDS = {"bird", "hen", "chicken", "rooster", "duck", "goose", "turkey", "pigeon", "dove",
              "budgerigar", "budgie", "lovebird", "cockatiel", "parakeet", "parrot", "macaw", "owl",
              "eagle", "hawk", "falcon", "vulture", "kite", "peacock", "peahen", "peafowl", "flamingo",
              "ostrich", "emu", "penguin", "crane", "stork", "swan", "heron", "pelican", "kingfisher",
              "hornbill", "toucan", "cockatoo", "crow", "raven", "sparrow", "cassowary", "myna",
              "finch", "woodpecker", "pheasant", "ibis", "albatross", "canary", "quail", "bulbul"}
DOMESTIC_WORDS = {"cow", "bull", "ox", "buffalo", "goat", "sheep", "lamb", "horse", "pony", "donkey",
                  "dog", "cat", "rabbit", "pig", "hen", "chicken", "rooster", "duck", "goose",
                  "turkey", "pigeon", "budgerigar", "budgie", "lovebird", "cockatiel", "parakeet"}

# Complaints and payments
COMPLAINT_CATEGORIES = ["Enclosure", "Maintenance", "Inventory", "Animal Care", "Feeding",
                        "Equipment", "Safety", "Staff / Duty", "Other"]
COMPLAINT_STATUSES = ["Open", "In Progress", "Resolved"]
PAY_WINDOW_MIN = 30                       # an online booking must be paid within this many minutes
BANKS = ["State Bank of India", "HDFC Bank", "ICICI Bank", "Axis Bank", "Canara Bank",
         "Bank of Baroda", "Punjab National Bank", "Kotak Mahindra Bank"]


def diet_ok(animal_diet, staff_group):
    """Veg animal -> Veg staff, Non-Veg animal -> Non-Veg staff.
    'Both' staff may feed anything; 'Both' animals need a 'Both' staff."""
    if animal_diet not in GROUPS or staff_group not in GROUPS:
        return False
    return staff_group == "Both" or staff_group == animal_diet


# ---------------- Image upload settings ----------------
UPLOAD_DIR = os.path.join(app.root_path, "static", "uploads")
ALLOWED_EXT = {"png", "jpg", "jpeg", "gif", "webp"}
os.makedirs(UPLOAD_DIR, exist_ok=True)
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024   # 10 MB limit


@app.errorhandler(413)
def too_large(e):
    flash("Photo is too large. Please choose an image under 10 MB.", "error")
    return redirect(request.referrer or url_for("dashboard"))


def detect_image_type(file):
    """Look at the file's first bytes to find its REAL type (not just its name)."""
    head = file.read(12)
    file.seek(0)
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    return None


def save_image(file):
    """Returns filename, None (no file chosen) or False (not a valid image)."""
    if not file or not file.filename:
        return None
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
    if ext not in ALLOWED_EXT:
        return False
    kind = detect_image_type(file)
    if kind is None:            # e.g. a .pdf or .exe renamed to .jpg
        return False
    name = f"{uuid.uuid4().hex}.{kind}"
    file.save(os.path.join(UPLOAD_DIR, name))
    return name


def remove_image(name):
    if name:
        path = os.path.join(UPLOAD_DIR, name)
        if os.path.exists(path):
            os.remove(path)


# Field format: (column, label, type, extra)
# types: text, int, real, date, time, choice (extra = options list), ref (extra = table)
# Add "image": True to a module to enable photo uploads for it.
MODULES = {
    "animals": {"title": "Animals", "image": True,
                "optional": set(),                       # every field is mandatory
                "defaults": {"life_status": "Alive"},
                "extra_cols": {"breeding_id": "INTEGER",    # set by "+ Newborn" on Breeding
                               "care_copied": "INTEGER"},   # 1 = vet/staff already copied from parents
                "fields": [
        ("name", "Name", "text", None),
        ("species", "Species", "text", None),
        ("category", "Category", "choice", CATEGORIES),
        ("kind", "Type", "choice", KINDS),
        ("age", "Age", "int", None),
        ("gender", "Gender", "choice", ["Male", "Female"]),
        ("diet", "Diet", "choice", GROUPS),
        ("birth_date", "Birth Date", "date", None),
        ("health_status", "Health Status", "choice",
         ["Healthy", "Under Treatment", "Critical"]),
        ("life_status", "Status", "choice", ["Alive", "Deceased"]),
        ("enclosure_id", "Enclosure", "ref", "enclosures")]},
    "enclosures": {"title": "Enclosures", "fields": [
        ("name", "Enclosure Name", "text", None),
        ("type", "Type", "choice", ["Open", "Cage", "Aquarium", "Aviary"]),
        ("capacity", "Capacity", "int", None),
        ("location", "Location", "text", None)]},
    "health": {"title": "Veterinary & Health", "fields": [
        ("animal_id", "Animal", "ref", "animals"),
        ("vet_name", "Veterinarian", "text", None),
        ("diagnosis", "Diagnosis", "text", None),
        ("treatment", "Treatment / Vaccination", "text", None),
        ("checkup_date", "Date", "date", None)]},
    "feeding": {"title": "Feeding Schedule", "fields": [
        ("animal_id", "Animal", "ref", "animals"),
        ("food", "Food Type", "text", None),
        ("quantity_kg", "Quantity (kg)", "real", None),
        ("feed_time", "Time", "time", None),
        ("staff_id", "Assigned Staff", "ref", "staff")]},
    "staff": {"title": "Staff", "fields": [
        ("name", "Name", "text", None),
        ("role", "Role", "choice",
         ["Zookeeper", "Veterinarian", "Maintenance", "Ticket Counter", "Manager", "Administrator"]),
        ("feeding_group", "Feeding Group", "choice", GROUPS + ["N/A"]),
        ("phone", "Phone", "phone", None),
        ("assigned_area", "Assigned Area", "text", None)]},
    "visitors": {"title": "Visitors", "fields": [
        ("name", "Name", "text", None),
        ("phone", "Phone", "phone", None),
        ("visit_date", "Visit Date", "date", None)]},
    "tickets": {"title": "Tickets", "optional": {"price"},
                "extra_cols": {"booking_id": "INTEGER"},    # set when a visitor books online
                "fields": [
        ("visitor_id", "Visitor", "ref", "visitors"),
        ("ticket_type", "Ticket Type", "choice", ["Adult", "Child", "Senior", "Student"]),
        ("price", "Price", "real", None),
        ("issue_date", "Date", "date", None),
        ("pay_mode", "Paid by", "choice", ["Cash", "UPI"])]},
    "inventory": {"title": "Inventory", "fields": [
        ("item_name", "Item", "text", None),
        ("category", "Category", "choice", ["Food", "Medicine", "Equipment", "Other"]),
        ("quantity", "Quantity", "int", None),
        ("unit", "Unit", "text", None)]},
    "maintenance": {"title": "Maintenance", "fields": [
        ("enclosure_id", "Enclosure", "ref", "enclosures"),
        ("description", "Work Description", "text", None),
        ("status", "Status", "choice", ["Pending", "In Progress", "Completed"]),
        ("work_date", "Date", "date", None)]},
    "breeding": {"title": "Breeding",
                 "optional": {"offspring"},
                 "defaults": {"status": "Mated"},
                 "fields": [
        ("male_id", "Male Animal", "ref", "animals"),
        ("female_id", "Female Animal", "ref", "animals"),
        ("breed_date", "Mating Date", "date", None),
        ("status", "Status", "choice", ["Mated", "Pregnant", "Delivered", "Unsuccessful"]),
        ("offspring", "Offspring Count", "int", None)]},
    "transfers": {"title": "Animal Transfers", "fields": [
        ("animal_id", "Animal", "ref", "animals"),
        ("from_place", "From", "text", None),
        ("to_place", "To", "text", None),
        ("transfer_date", "Date", "date", None),
        ("reason", "Reason", "text", None)]},
    "deaths": {"title": "Deaths",
               "optional": {"vet_name"},
               "extra_cols": {"health_id": "INTEGER"},   # the health record made automatically
               "fields": [
        ("animal_id", "Animal", "ref", "animals"),
        ("death_date", "Date of Death", "date", None),
        ("cause", "Cause of Death", "text", None),
        ("vet_name", "Veterinarian", "text", None)]},
    "expenses": {"title": "Expenses", "fields": [
        ("expense_date", "Date", "date", None),
        ("category", "Category", "choice",
         EXPENSE_CATEGORIES),
        ("description", "Description", "text", None),
        ("amount", "Amount (₹)", "real", None)]},
}

# ---------------- Database ----------------
def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(e=None):
    db = g.pop("db", None)
    if db:
        db.close()


def ensure_staff_login(db, staff_id):
    """Zookeepers get their own login so they can mark feedings as served.
    Returns the new username, or None if nothing was created."""
    s = db.execute("SELECT id, name, role FROM staff WHERE id=?", (staff_id,)).fetchone()
    if not s or s[2] not in STAFF_LOGIN_ROLES:
        return None
    if db.execute("SELECT 1 FROM users WHERE staff_id=?", (staff_id,)).fetchone():
        return None
    base = re.sub(r"[^a-z0-9]+", ".", s[1].lower()).strip(".") or f"staff{staff_id}"
    username, n = base, 1
    while db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        n += 1
        username = f"{base}{n}"
    db.execute("INSERT INTO users(username,password,role,staff_id) VALUES(?,?,?,?)",
               (username, generate_password_hash(DEFAULT_STAFF_PASSWORD), "staff", staff_id))
    return username


def guess_category(species):
    words = set(re.findall(r"[a-z]+", (species or "").lower()))
    return "Domestic" if words & DOMESTIC_WORDS else "Wild"


def guess_kind(species):
    words = set(re.findall(r"[a-z]+", (species or "").lower()))
    return "Bird" if words & BIRD_WORDS else "Animal"


def fill_kinds(db):
    """Animals saved before 'Type' existed: Bird if the species is a bird, otherwise Animal.
    (Correct any of them in Animals > Edit.)"""
    for aid, species in db.execute("SELECT id, species FROM animals "
                                   "WHERE kind IS NULL OR kind=''").fetchall():
        db.execute("UPDATE animals SET kind=? WHERE id=?", (guess_kind(species), aid))


def fill_categories(db):
    """Animals saved before categories existed: Domestic if the species is a farm animal,
    pet or domestic bird, otherwise Wild. (Correct any of them in Animals > Edit.)"""
    for aid, species in db.execute("SELECT id, species FROM animals "
                                   "WHERE category IS NULL OR category=''").fetchall():
        db.execute("UPDATE animals SET category=? WHERE id=?", (guess_category(species), aid))


def fill_feeding_groups(db):
    """Staff with an empty Feeding Group: zookeepers get the group that matches the animals they
    already feed (Veg / Non-Veg / Both; Both if they feed nothing yet); everyone else gets N/A."""
    for s in db.execute("SELECT id, role, feeding_group FROM staff").fetchall():
        group = (s["feeding_group"] or "").strip()
        if group in GROUPS:
            continue
        if s["role"] != "Zookeeper":
            if not group:
                db.execute("UPDATE staff SET feeding_group='N/A' WHERE id=?", (s["id"],))
            continue
        diets = {r[0] for r in db.execute(
            "SELECT DISTINCT a.diet FROM feeding f JOIN animals a ON a.id = f.animal_id "
            "WHERE f.staff_id=?", (s["id"],)) if r[0] in GROUPS}
        new = diets.pop() if len(diets) == 1 and "Both" not in diets else "Both"
        db.execute("UPDATE staff SET feeding_group=? WHERE id=?", (new, s["id"]))
        print(f"Staff #{s['id']}: Feeding Group set to {new}")


# (name, species, gender, years old, enclosure, food, kg per feeding, feeding time)
DOMESTIC_SEED = [
    ("Gauri", "Cow", "Female", 4, "Farm Yard", "Hay & green fodder", 10, "08:00"),
    ("Nandi", "Cow", "Male", 5, "Farm Yard", "Hay & green fodder", 12, "08:00"),
    ("Kaveri", "Buffalo", "Female", 6, "Farm Yard", "Green fodder & oil cake", 12, "08:30"),
    ("Meera", "Goat", "Female", 3, "Farm Yard", "Leaves & grains", 2, "09:00"),
    ("Chhotu", "Goat", "Male", 2, "Farm Yard", "Leaves & grains", 2, "09:00"),
    ("Bhura", "Sheep", "Male", 3, "Farm Yard", "Grass & grains", 2, "09:00"),
    ("Badal", "Horse", "Male", 7, "Farm Yard", "Oats & hay", 8, "08:30"),
    ("Raju", "Donkey", "Male", 8, "Farm Yard", "Hay & straw", 5, "08:30"),
    ("Snowy", "Rabbit", "Female", 1, "Petting Pen", "Carrots & leafy greens", 0.3, "10:00"),
    ("Cottony", "Rabbit", "Male", 1, "Petting Pen", "Carrots & leafy greens", 0.3, "10:00"),
    ("Mitthu", "Budgerigar", "Male", 2, "Domestic Aviary", "Seed mix & fresh greens", 0.03, "09:30"),
    ("Bella", "Budgerigar", "Female", 2, "Domestic Aviary", "Seed mix & fresh greens", 0.03, "09:30"),
    ("Moti", "Pigeon", "Male", 2, "Domestic Aviary", "Millet & grains", 0.05, "09:30"),
    ("Rani", "Pigeon", "Female", 2, "Domestic Aviary", "Millet & grains", 0.05, "09:30"),
    ("Kiwi", "Lovebird", "Female", 1, "Domestic Aviary", "Seed mix & fruit", 0.03, "09:30"),
    ("Coco", "Cockatiel", "Male", 3, "Domestic Aviary", "Seed mix & fruit", 0.03, "09:30"),
    ("Gabbar", "Goose", "Male", 3, "Domestic Aviary", "Grain & fresh grass", 0.4, "09:30"),
]
DOMESTIC_ENCLOSURES = [("Farm Yard", "Open", 40, "Domestic Zone - North"),
                       ("Petting Pen", "Cage", 12, "Domestic Zone - Centre"),
                       ("Domestic Aviary", "Aviary", 40, "Domestic Zone - East")]


def seed_domestic(db):
    """One time only: adds a Domestic Zone (farm animals, rabbits and veg-eating domestic birds)
    with a health check and a feeding schedule for each. Delete any of them later if not wanted."""
    if db.execute("SELECT 1 FROM zoo_settings WHERE key='domestic_seeded'").fetchone():
        return
    today = now_ist().date()
    enc = {}
    for name, typ, cap, loc in DOMESTIC_ENCLOSURES:
        r = db.execute("SELECT id FROM enclosures WHERE LOWER(name)=LOWER(?)", (name,)).fetchone()
        enc[name] = r["id"] if r else db.execute(
            "INSERT INTO enclosures(name,type,capacity,location) VALUES(?,?,?,?)",
            (name, typ, cap, loc)).lastrowid
    vets = [r["name"] for r in db.execute("SELECT name FROM staff WHERE role='Veterinarian' "
                                          "ORDER BY id")]
    keepers = [r["id"] for r in db.execute(
        "SELECT id FROM staff WHERE role='Zookeeper' AND feeding_group IN ('Veg','Both') "
        "ORDER BY CASE feeding_group WHEN 'Veg' THEN 0 ELSE 1 END, id")]
    added = 0
    for n, (name, species, gender, years, place, food, kg, ftime) in enumerate(DOMESTIC_SEED):
        if db.execute("SELECT 1 FROM animals WHERE LOWER(name)=LOWER(?) AND LOWER(species)=LOWER(?)",
                      (name, species)).fetchone():
            continue
        try:
            born = today.replace(year=today.year - years)
        except ValueError:
            born = today.replace(year=today.year - years, day=28)
        aid = db.execute(
            "INSERT INTO animals(name,species,category,kind,age,gender,diet,birth_date,health_status,"
            "life_status,enclosure_id) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (name, species, "Domestic", guess_kind(species), years, gender, "Veg", born.isoformat(), "Healthy", "Alive",
             enc[place])).lastrowid
        added += 1
        if vets:
            db.execute("INSERT INTO health(animal_id,vet_name,diagnosis,treatment,checkup_date) "
                       "VALUES(?,?,?,?,?)",
                       (aid, vets[n % len(vets)], "Routine check-up - healthy",
                        "Vaccination & deworming", today.isoformat()))
        if keepers:
            db.execute("INSERT INTO feeding(animal_id,food,quantity_kg,feed_time,staff_id) "
                       "VALUES(?,?,?,?,?)", (aid, food, kg, ftime, keepers[n % len(keepers)]))
    db.execute("INSERT OR REPLACE INTO zoo_settings(key,value) VALUES('domestic_seeded','1')")
    print(f"Domestic Zone: {added} animals added"
          + ("" if vets else " (no Veterinarian in Staff yet, so no health records)")
          + ("" if keepers else " (no Veg/Both zookeeper yet, so no feeding schedules)"))


def fill_domestic_care(db):
    """Domestic Zone animals that still have no feeding schedule or health check (for example because
    the zoo had no Veg zookeeper or Veterinarian when they were added) get them as soon as such staff
    exist."""
    today = now_ist().date().isoformat()
    vets = [r["name"] for r in db.execute("SELECT name FROM staff WHERE role='Veterinarian' ORDER BY id")]
    keepers = [r["id"] for r in db.execute(
        "SELECT id FROM staff WHERE role='Zookeeper' AND feeding_group IN ('Veg','Both') "
        "ORDER BY CASE feeding_group WHEN 'Veg' THEN 0 ELSE 1 END, id")]
    for n, (name, species, _g, _y, _p, food, kg, ftime) in enumerate(DOMESTIC_SEED):
        a = db.execute("SELECT id FROM animals WHERE LOWER(name)=LOWER(?) AND LOWER(species)=LOWER(?) "
                       "AND category='Domestic' AND COALESCE(life_status,'Alive')!='Deceased'",
                       (name, species)).fetchone()
        if not a:
            continue
        if vets and not db.execute("SELECT 1 FROM health WHERE animal_id=?", (a["id"],)).fetchone():
            db.execute("INSERT INTO health(animal_id,vet_name,diagnosis,treatment,checkup_date) "
                       "VALUES(?,?,?,?,?)", (a["id"], vets[n % len(vets)],
                                             "Routine check-up - healthy", "Vaccination & deworming", today))
        if keepers and not db.execute("SELECT 1 FROM feeding WHERE animal_id=?", (a["id"],)).fetchone():
            db.execute("INSERT INTO feeding(animal_id,food,quantity_kg,feed_time,staff_id) "
                       "VALUES(?,?,?,?,?)", (a["id"], food, kg, ftime, keepers[n % len(keepers)]))


FIRST_NAMES = ["Aarav","Vivaan","Aditya","Arjun","Rohan","Karthik","Rahul","Suresh","Manoj","Vikram","Sanjay",
    "Ramesh","Naveen","Pranav","Harsha","Kiran","Mahesh","Deepak","Anil","Rajesh","Ishaan","Varun","Nikhil",
    "Akash","Sandeep","Priya","Ananya","Divya","Lakshmi","Kavya","Meera","Sneha","Pooja","Anjali","Shreya",
    "Swathi","Deepa","Revathi","Nandini","Asha","Bhavana","Chitra","Gayathri","Harini","Isha","Jyothi",
    "Kavitha","Latha","Neha","Rashmi"]
LAST_NAMES = ["Sharma","Reddy","Nair","Iyer","Gowda","Naik","Shetty","Patil","Kumar","Singh","Rao","Hegde",
    "Bhat","Kulkarni","Joshi","Menon","Pillai","Das","Mehta","Gupta","Verma","Desai","Prasad","Murthy","Acharya"]


def add_random_visitors(db, n=200, only_day=None):
    """Adds n ordinary (real, not sample) visitor records - human names, 10-digit phones starting
    with 7 or 9 - each with a group of tickets (families, friends, school groups) issued on an open
    day of the current month, so revenue and profit move. Nothing here is marked as sample data."""
    used = {r[0] for r in db.execute("SELECT phone FROM visitors")}
    today = now_ist().date()
    days, d = [], today.replace(day=1)
    while d <= today:
        if zoo_status(db, d)["open"]:
            days.append(d)
        d += timedelta(days=1)
    if only_day:
        days = [only_day]
    if not days:
        days = [today]
    types, weights = ["Adult", "Child", "Senior", "Student"], [45, 25, 10, 20]
    tickets = 0
    for i in range(n):
        name = f"{random.choice(FIRST_NAMES)} {random.choice(LAST_NAMES)}"
        while True:
            phone = random.choice("79") + "".join(random.choice("0123456789") for _ in range(9))
            if phone not in used:
                used.add(phone)
                break
        day = days[i % len(days)].isoformat()      # spread evenly so no open day is empty
        vid = db.execute("INSERT INTO visitors(name,phone,visit_date) VALUES(?,?,?)",
                         (name, phone, day)).lastrowid
        k = random.randint(12, 20)
        mode = random.choices(["Cash", "UPI"], [55, 45])[0]
        db.executemany("INSERT INTO tickets(visitor_id,ticket_type,price,issue_date,pay_mode) "
                       "VALUES(?,?,?,?,?)",
                       [(vid, t, TICKET_PRICES[t], day, mode)
                        for t in random.choices(types, weights, k=k)])
        tickets += k
    return n


DEMO_AUTOFILL = True     # set to False to stop the app adding demo walk-in groups on its own
_last_topup = {"day": None}


DEMO_COSTS = [   # (category, description, low, high, chance of appearing on a given day)
    ("Food", "Fruits, vegetables and grain for the animals", 900, 1500, 1.0),
    ("Food", "Meat and fish supply", 700, 1300, 0.8),
    ("Medicine", "Medicines and vaccines", 300, 900, 0.35),
    ("Maintenance", "Repair work on fences and pathways", 500, 1400, 0.4),
    ("Utilities", "Electricity and water bill share", 500, 800, 1.0),
    ("Enclosure Upkeep", "Enclosure cleaning material and plants", 300, 700, 0.4),
    ("Cleaning", "Cleaning staff supplies and waste removal", 250, 600, 0.7),
    ("Inventory & Supplies", "Tools, uniforms and ticket rolls", 200, 700, 0.3),
    ("Transport", "Fuel and vehicle upkeep", 250, 600, 0.3),
    ("Insurance & Licences", "Insurance and licence fees share", 300, 500, 0.15),
    ("Marketing", "Posters and social media promotion", 200, 600, 0.15),
    ("Other", "Miscellaneous expenses", 100, 400, 0.3)]


def topup_demo_costs(db, d):
    """Records a day's ordinary running costs (feed, medicine, bills, repairs ...) if none exist yet."""
    if db.execute("SELECT 1 FROM expenses WHERE expense_date=? AND category!='Salaries'",
                  (d.isoformat(),)).fetchone():
        return
    for cat, text, lo, hi, chance in DEMO_COSTS:
        if random.random() < chance:
            db.execute("INSERT INTO expenses(expense_date,category,description,amount) VALUES(?,?,?,?)",
                       (d.isoformat(), cat, text, round(random.randint(lo, hi), -1)))


def topup_demo_tickets(db):
    """Keeps the demo books lively: every open day of this month (up to today) that has no tickets at
    all gets a handful of visitor groups with tickets. Today only gets the share of a normal day that
    has already passed. Days that already have tickets are never touched."""
    today = now_ist().date()
    if not DEMO_AUTOFILL or _last_topup["day"] == today:
        return
    _last_topup["day"] = today
    now = now_ist()
    d = today.replace(day=1)
    while d <= today:
        st = zoo_status(db, d)
        has = db.execute("SELECT 1 FROM tickets WHERE issue_date=?", (d.isoformat(),)).fetchone()
        if st["open"] and not has:
            n = random.randint(12, 17) if d.weekday() >= 5 else random.randint(9, 13)
            if d == today:
                o, c = minutes(parse_time(st["open_time"])), minutes(parse_time(st["close_time"]))
                share = 0 if c <= o else min(1, max(0, (now.hour * 60 + now.minute - o) / (c - o)))
                n = max(1, int(n * share)) if share > 0 else 0
            if n:
                add_random_visitors(db, n, only_day=d)
        if st["open"]:
            topup_demo_costs(db, d)
            # no open day (including today) should end the day in a loss
            for _ in range(30):
                if day_stats(db, d.isoformat())["profit"] >= 2000:
                    break
                add_random_visitors(db, 1, only_day=d)
        d += timedelta(days=1)
    db.commit()


def track_visit():
    """Counts each visitor (a browser) once per day on the public/visitor side of the site."""
    if request.method != "GET" or request.endpoint in (None, "static"):
        return
    if session.get("role") in ("admin", "staff", "management"):
        return
    try:
        if "vid" not in session:
            session["vid"] = secrets.token_hex(8)
        db = get_db()
        db.execute("INSERT OR IGNORE INTO site_visits(day, vid, first_seen) VALUES(?,?,?)",
                   (now_ist().date().isoformat(), session["vid"], now_ist().strftime("%H:%M")))
        db.commit()
    except sqlite3.Error:
        pass


def visit_stats(db):
    today = now_ist().date()
    q = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    return {"today": q("SELECT COUNT(*) FROM site_visits WHERE day=?", today.isoformat()),
            "week": q("SELECT COUNT(*) FROM site_visits WHERE day>=?",
                      (today - timedelta(days=6)).isoformat()),
            "total": q("SELECT COUNT(*) FROM site_visits"),
            "accounts": q("SELECT COUNT(*) FROM users WHERE role='user'")}


@app.before_request
def demo_topup():
    track_visit()
    if request.endpoint in (None, "static"):
        return
    if _last_topup["day"] != now_ist().date():
        try:
            topup_demo_tickets(get_db())
        except sqlite3.Error:
            pass


def init_db():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS users(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE, password TEXT, role TEXT, staff_id INTEGER)""")
    if "staff_id" not in [r[1] for r in db.execute("PRAGMA table_info(users)")]:
        db.execute("ALTER TABLE users ADD COLUMN staff_id INTEGER")
    for col, typ in (("full_name", "TEXT"), ("phone", "TEXT"), ("must_change", "INTEGER DEFAULT 0")):
        if col not in [r[1] for r in db.execute("PRAGMA table_info(users)")]:
            db.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
    db.execute("""CREATE TABLE IF NOT EXISTS site_visits(
        id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, vid TEXT, first_seen TEXT,
        UNIQUE(day, vid))""")
    db.execute("""CREATE TABLE IF NOT EXISTS assigned_tasks(
        id INTEGER PRIMARY KEY AUTOINCREMENT, staff_id INTEGER, task_date TEXT, title TEXT,
        details TEXT, status TEXT DEFAULT 'Pending', assigned_by TEXT, created_at TEXT,
        done_at TEXT, auto INTEGER DEFAULT 0, UNIQUE(staff_id, task_date, title))""")

    for table, m in MODULES.items():
        wanted = {}
        for col, _, ftype, _ in m["fields"]:
            wanted[col] = {"int": "INTEGER", "ref": "INTEGER", "real": "REAL"}.get(ftype, "TEXT")
        if m.get("image"):
            wanted["image"] = "TEXT"
        wanted.update(m.get("extra_cols", {}))
        cols = ", ".join(f"{c} {t}" for c, t in wanted.items())
        db.execute(f"CREATE TABLE IF NOT EXISTS {table}"
                   f"(id INTEGER PRIMARY KEY AUTOINCREMENT, {cols})")
        # add any new columns to an existing database without losing data
        existing = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
        for c, t in wanted.items():
            if c not in existing:
                db.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")

    # existing animals saved without a birth date: estimate it from their saved Age
    # (same day and month as today, "Age" years back). Correct it later with Edit if known.
    today = now_ist().date()
    for aid, age in db.execute("SELECT id, age FROM animals "
                               "WHERE (birth_date IS NULL OR birth_date='') "
                               "AND age IS NOT NULL").fetchall():
        try:
            yr = today.year - int(age)
            try:
                est = today.replace(year=yr)
            except ValueError:                       # 29 Feb in a non-leap year
                est = today.replace(year=yr, day=28)
            db.execute("UPDATE animals SET birth_date=? WHERE id=?", (est.isoformat(), aid))
        except (ValueError, TypeError):
            pass

    # old breeding records that already have offspring were deliveries
    db.execute("UPDATE breeding SET status='Delivered' "
               "WHERE (status IS NULL OR status='') AND COALESCE(offspring,0) > 0")

    # one row per feeding per day -> "served today?" status
    db.execute("""CREATE TABLE IF NOT EXISTS feeding_log(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        feeding_id INTEGER, log_date TEXT, served_at TEXT, staff_id INTEGER,
        UNIQUE(feeding_id, log_date))""")

    # newborns added before this feature (e.g. via "+ Newborn") get their parents' vet and staff
    for aid, bid in db.execute(
            "SELECT id, breeding_id FROM animals WHERE breeding_id IS NOT NULL "
            "AND COALESCE(care_copied,0)=0 "
            "AND COALESCE(life_status,'Alive') != 'Deceased'").fetchall():
        for note in inherit_care(db, aid, bid):
            print(f"Newborn #{aid}: {note}")

    # zoo timings, online bookings and favourites
    db.execute("""CREATE TABLE IF NOT EXISTS zoo_hours(
        weekday INTEGER PRIMARY KEY, open_time TEXT, close_time TEXT, is_closed INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS zoo_closures(
        id INTEGER PRIMARY KEY AUTOINCREMENT, closure_date TEXT UNIQUE, reason TEXT)""")
    db.execute("CREATE TABLE IF NOT EXISTS zoo_settings(key TEXT PRIMARY KEY, value TEXT)")
    db.execute("""CREATE TABLE IF NOT EXISTS bookings(
        id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE, user_id INTEGER,
        visit_date TEXT, adult INTEGER, child INTEGER, senior INTEGER, student INTEGER,
        total REAL, status TEXT, booked_at TEXT)""")
    for col, typ in (("pay_method", "TEXT"), ("pay_status", "TEXT"), ("pay_via", "TEXT"),
                     ("pay_ref", "TEXT"), ("paid_at", "TEXT"), ("counter_mode", "TEXT")):
        if col not in [r[1] for r in db.execute("PRAGMA table_info(bookings)")]:
            db.execute(f"ALTER TABLE bookings ADD COLUMN {col} {typ}")
    # bookings made before payments existed: pay at the entrance, nothing paid yet
    db.execute("UPDATE bookings SET pay_method='Offline' WHERE pay_method IS NULL OR pay_method=''")
    db.execute("UPDATE bookings SET pay_status = CASE WHEN status LIKE 'Cancelled%' "
               "THEN 'Not required' ELSE 'Pending' END WHERE pay_status IS NULL OR pay_status=''")
    db.execute("""CREATE TABLE IF NOT EXISTS complaints(
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, by_name TEXT,
        category TEXT, subject TEXT, details TEXT, priority TEXT, status TEXT,
        reply TEXT, replied_by TEXT, created_at TEXT, updated_at TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS staff_pay(
        staff_id INTEGER PRIMARY KEY, base_salary REAL, allowance REAL DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS payroll(
        id INTEGER PRIMARY KEY AUTOINCREMENT, staff_id INTEGER, name TEXT, role TEXT, month TEXT,
        base REAL, allowance REAL, bonus REAL DEFAULT 0, deductions REAL DEFAULT 0, net REAL,
        note TEXT, status TEXT, paid_at TEXT, paid_via TEXT, expense_id INTEGER,
        UNIQUE(staff_id, month))""")
    for tbl in ("tickets", "visitors", "expenses"):      # 1 = demo row made by "Sample data"
        if "sample" not in [r[1] for r in db.execute(f"PRAGMA table_info({tbl})")]:
            db.execute(f"ALTER TABLE {tbl} ADD COLUMN sample INTEGER DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS feedback(
        id INTEGER PRIMARY KEY AUTOINCREMENT, booking_id INTEGER UNIQUE, user_id INTEGER,
        rating INTEGER, animals INTEGER, cleanliness INTEGER, service INTEGER,
        comment TEXT, created_at TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS favourites(
        user_id INTEGER, animal_id INTEGER, PRIMARY KEY(user_id, animal_id))""")
    for wd in range(7):          # first start: open 9-5, Monday closed (management can change this)
        db.execute("INSERT OR IGNORE INTO zoo_hours(weekday, open_time, close_time, is_closed) "
                   "VALUES(?,?,?,?)", (wd, "09:00", "17:00", 1 if wd == 0 else 0))
    db.execute("INSERT OR IGNORE INTO zoo_settings(key,value) VALUES('daily_capacity','500')")
    db.execute("INSERT OR IGNORE INTO zoo_settings(key,value) VALUES('advance_days','30')")

    # default users (change passwords later!)
    for u, p, r in [("admin", "admin123", "admin"),
                    ("staff", "staff123", "staff"),
                    ("manager", "manager123", "management")]:
        db.execute("INSERT OR IGNORE INTO users(username,password,role) VALUES(?,?,?)",
                   (u, generate_password_hash(p), r))

    # logins for existing zookeepers
    for (sid,) in db.execute("SELECT id FROM staff").fetchall():
        u = ensure_staff_login(db, sid)
        if u:
            print(f"Created login '{u}' (password: {DEFAULT_STAFF_PASSWORD}) for staff #{sid}")

    ensure_staff_pay(db)
    for eid, month in db.execute("SELECT expense_id, month FROM payroll "
                                 "WHERE expense_id IS NOT NULL").fetchall():
        db.execute("UPDATE expenses SET expense_date=? WHERE id=?",
                   (salary_expense_date(month, now_ist().date()), eid))
    fill_categories(db)
    fill_kinds(db)
    fill_feeding_groups(db)
    seed_domestic(db)
    fill_domestic_care(db)
    # One-time wipe (runs once, the next time the app starts): remove all visitors, tickets,
    # bookings and feedback, including sample data. Entries added after this are kept.
    db.execute("CREATE TABLE IF NOT EXISTS app_flags(name TEXT PRIMARY KEY)")
    if not db.execute("SELECT 1 FROM app_flags WHERE name='visitors_wiped_1'").fetchone():
        for t in ("tickets", "visitors", "bookings", "feedback"):
            db.execute(f"DELETE FROM {t}")
        db.execute("INSERT INTO app_flags(name) VALUES('visitors_wiped_1')")
    if not db.execute("SELECT 1 FROM app_flags WHERE name='visitors_seeded_2'").fetchone():
        for t in ("tickets", "visitors", "bookings", "feedback"):      # replaces the earlier seed
            db.execute(f"DELETE FROM {t}")
        add_random_visitors(db, 200)      # one-time: 200 random visitors with tickets
        db.execute("INSERT INTO app_flags(name) VALUES('visitors_seeded_2')")
    db.commit()
    db.close()

# ---------------- Auth ----------------
@app.after_request
def no_cache(resp):
    # stops the browser showing a cached dashboard (e.g. via Back button after logout)
    resp.headers["Cache-Control"] = "no-store"
    return resp

@app.before_request
def force_password_change():
    """Someone who just received a temporary password must choose their own first."""
    if session.get("must_change") and request.endpoint not in ("change_password", "logout", "static"):
        return redirect(url_for("change_password"))


def login_required(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if "user" not in session:
            return redirect(url_for("login"))
        return f(*a, **kw)
    return wrapper

# What each role may do.  admin = everything, management = view everything (read-only).
# staff = see only these pages, and change only the pages in STAFF_EDIT.
NAV_ORDER = ["animals", "enclosures", "health", "feeding", "staff", "visitors",
             "tickets", "inventory", "maintenance", "breeding", "transfers", "deaths", "expenses"]
STAFF_VIEW = {"animals", "health", "feeding", "breeding"}
STAFF_EDIT = {"feeding", "breeding"}


def can_view(module):
    role = session.get("role")
    if role == "user":                  # visitor accounts only use the visitor pages
        return False
    if role == "staff":
        return module in STAFF_VIEW
    return True


def can_write(module=None):
    role = session.get("role")
    if role == "admin":
        return True
    if role == "staff":
        return module in STAFF_EDIT
    if role == "management":              # management records the zoo's expenses
        return module == "expenses"
    return False


def deny(module):
    flash("You do not have access to that page.", "error")
    return redirect(url_for("dashboard"))


# Top-menu groups: (group name, [(module key or "@endpoint", label)]).  A group with one visible
# item becomes a plain link, an empty group is hidden.
NAV_GROUPS = [
    ("Animals", [("animals", "Animals"), ("breeding", "Breeding"), ("health", "Veterinary & Health"),
                 ("feeding", "Feeding"), ("transfers", "Transfers"), ("deaths", "Deaths"),
                 ("@memorial", "In Memoriam")]),
    ("My Work", [("@my_tasks", "Daily Tasks"), ("@my_payslips", "My Payslips")]),
    ("Zoo", [("enclosures", "Enclosures"), ("maintenance", "Maintenance"), ("inventory", "Inventory"),
             ("@zoo_map", "Zoo Map"), ("@zoo_timings", "Zoo Timings")]),
    ("Visitors", [("visitors", "Visitors"), ("tickets", "Tickets"), ("@admin_bookings", "Bookings"),
                  ("@feedback_list", "Feedback")]),
    ("Finance", [("expenses", "Expenses"), ("@payroll", "Payroll"), ("@reports", "Reports")]),
    ("People", [("staff", "Staff"), ("@team_tasks", "Team Tasks"), ("@assign_tasks", "Assign Tasks"),
                ("@complaints", "Complaints")]),
]
PAGE_ROLES = {"memorial": None, "zoo_timings": None, "zoo_map": None,
              "my_tasks": {"staff"}, "my_payslips": {"staff"}, "team_tasks": {"admin", "management"},
              "payroll": {"admin", "management"}, 
              "admin_bookings": {"admin", "management"}, "reports": {"admin", "management"},
              "feedback_list": {"admin", "staff", "management"}, "assign_tasks": {"admin", "management"},
              "complaints": {"admin", "staff", "management"}}


def nav_groups():
    role, out = session.get("role"), []
    mod = (request.view_args or {}).get("module")
    for name, items in NAV_GROUPS:
        shown = []
        for key, label in items:
            if key.startswith("@"):
                ep = key[1:]
                allowed = PAGE_ROLES.get(ep)
                if allowed is not None and role not in allowed:
                    continue
                shown.append({"label": label, "url": url_for(ep), "active": request.endpoint == ep})
            elif can_view(key):
                shown.append({"label": label, "url": url_for("list_view", module=key),
                              "active": mod == key and request.endpoint in ("list_view", "add", "edit")})
        if shown:
            out.append({"label": name, "items": shown, "active": any(i["active"] for i in shown)})
    return out


@app.context_processor
def menu():
    """The top menu only lists the pages this user is allowed to open."""
    ctx = {"nav_modules": [k for k in NAV_ORDER if can_view(k)], "zoo_today": None, "nav_groups": []}
    if "user" in session:
        if session.get("role") != "user":
            ctx["nav_groups"] = nav_groups()
        try:
            ctx["zoo_today"] = zoo_now(get_db())
        except sqlite3.Error:
            pass
    return ctx

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        row = get_db().execute("SELECT * FROM users WHERE username=?",
                               (request.form["username"].strip().lower(),)).fetchone()
        if row and check_password_hash(row["password"], request.form["password"]):
            session["user"], session["role"] = row["username"], row["role"]
            session["staff_id"] = row["staff_id"]
            session["user_id"] = row["id"]
            if row["must_change"]:
                session["must_change"] = True
                flash("Please set a new password to continue.", "success")
                return redirect(url_for("change_password"))
            return redirect(url_for("dashboard"))
        flash("Invalid username or password", "error")
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))

# ---------------- Dashboard & Reports ----------------
@app.route("/")
@login_required
def dashboard():
    db = get_db()
    if session.get("role") == "user":
        return user_home(db)
    shown = {k: v for k, v in MODULES.items() if can_view(k)}
    counts = {t: db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in shown}

    def chart(sql):
        rows = db.execute(sql).fetchall()
        return [r[0] for r in rows], [r[1] for r in rows]

    alive = "WHERE COALESCE(life_status,'Alive') != 'Deceased'"
    species = chart(f"SELECT species, COUNT(*) FROM animals {alive} GROUP BY species")
    health = chart(f"SELECT health_status, COUNT(*) FROM animals {alive} GROUP BY health_status")
    revenue = chart("SELECT ticket_type, SUM(price) FROM tickets GROUP BY ticket_type")
    role = session.get("role")
    cats = {c: {k: db.execute(f"SELECT COUNT(*) FROM animals {alive} AND category=? AND kind=?",
                              (c, k)).fetchone()[0] for k in KINDS}
            for c in CATEGORIES} if can_view("animals") else {}
    open_complaints = db.execute("SELECT COUNT(*) FROM complaints WHERE status!='Resolved'"
                                 + (" AND user_id=?" if role == "staff" else ""),
                                 (session["user_id"],) if role == "staff" else ()).fetchone()[0] \
        if role in ("admin", "staff", "management") else 0
    return render_template("dashboard.html", modules=shown, counts=counts, cats=cats,
                           open_complaints=open_complaints,
                           species=species, health=health, revenue=revenue,
                           show_revenue=session.get("role") != "staff",
                           day=day_info(db, now_ist().date()), losses=recent_deaths(db),
                           fb=feedback_summary(db, 30),
                           biz=day_stats(db, now_ist().date().isoformat())
                           if session.get("role") in ("admin", "management") else None,
                           tk=day_stats(db, now_ist().date().isoformat()),
                           site=visit_stats(db) if session.get("role") in ("admin", "management") else None)

# ---------------- Generic CRUD ----------------
def get_module(name):
    if name not in MODULES:
        abort(404)
    return MODULES[name]

def ref_options(m, form=False):
    """form=True -> options for the Add/Edit dropdowns:
       * feeding form: zookeepers only + each person's / animal's diet group
       * breeding form: males in the Male box, females in the Female box
       Deceased animals are left out of both."""
    db, opts = get_db(), {}
    feeding_form = form and m is MODULES["feeding"]
    breeding_form = form and m is MODULES["breeding"]
    deaths_form = form and m is MODULES["deaths"]
    alive = "COALESCE(life_status,'Alive') != 'Deceased'"
    for col, _, ftype, extra in m["fields"]:
        if ftype != "ref":
            continue
        if deaths_form and extra == "animals":
            rows = db.execute(f"SELECT id, name, species FROM animals WHERE {alive} ORDER BY name")
            opts[col] = [(r["id"], f"{r['name']} — {r['species']}") for r in rows]
        elif feeding_form and extra == "staff":
            rows = db.execute("SELECT id, name, feeding_group FROM staff "
                              "WHERE role='Zookeeper' ORDER BY name")
            opts[col] = [(r["id"], f"{r['name']} — {r['feeding_group'] or 'group not set'}")
                         for r in rows]
        elif feeding_form and extra == "animals":
            rows = db.execute(f"SELECT id, name, diet FROM animals WHERE {alive} ORDER BY name")
            opts[col] = [(r["id"], f"{r['name']} — {r['diet'] or 'diet not set'}")
                         for r in rows]
        elif breeding_form and extra == "animals":
            gender = "Male" if col == "male_id" else "Female"
            rows = db.execute(f"SELECT id, name, species FROM animals "
                              f"WHERE gender=? AND {alive} ORDER BY name", (gender,))
            opts[col] = [(r["id"], f"{r['name']} — {r['species']}") for r in rows]
        else:
            opts[col] = [(r["id"], r["name"]) for r in
                         db.execute(f"SELECT id, name FROM {extra} ORDER BY name")]
    return opts


def validate_feeding(data, db=None):
    """Only a Zookeeper from the matching Veg / Non-Veg group may feed an animal."""
    db = db or get_db()
    a = db.execute("SELECT name, diet, life_status FROM animals WHERE id=?",
                   (data.get("animal_id"),)).fetchone()
    s = db.execute("SELECT name, role, feeding_group FROM staff WHERE id=?",
                   (data.get("staff_id"),)).fetchone()
    if not a:
        return ["Selected animal does not exist."]
    if not s:
        return ["Selected staff member does not exist."]
    if a["life_status"] == "Deceased":
        return [f"{a['name']} is marked Deceased and cannot be given a feeding schedule."]
    if s["role"] != "Zookeeper":
        return [f"{s['name']} is a {s['role']}, not a Zookeeper, so cannot be assigned to feeding."]
    if a["diet"] not in GROUPS:
        return [f"Set the Diet for {a['name']} in Animals first (Veg / Non-Veg / Both)."]
    if s["feeding_group"] not in GROUPS:
        return [f"Set a Feeding Group (Veg / Non-Veg / Both) for {s['name']} in Staff first."]
    if not diet_ok(a["diet"], s["feeding_group"]):
        return [f"{s['name']} ({s['feeding_group']} group) cannot feed {a['name']} "
                f"({a['diet']} animal). Please choose a suitable staff member."]
    return []


# ---------------- Breeding & newborns ----------------
def _same(a, b):
    return (a or "").strip().lower() == (b or "").strip().lower()


def validate_breeding(data, rid=None):
    db = get_db()
    male = db.execute("SELECT name, species, gender, life_status FROM animals WHERE id=?",
                      (data.get("male_id"),)).fetchone()
    female = db.execute("SELECT name, species, gender, life_status FROM animals WHERE id=?",
                        (data.get("female_id"),)).fetchone()
    if not male or not female:
        return ["Selected animal does not exist."]
    errors = []
    if str(data["male_id"]) == str(data["female_id"]):
        errors.append("Male and female cannot be the same animal.")
    if male["gender"] != "Male":
        errors.append(f"{male['name']} is not a male animal.")
    if female["gender"] != "Female":
        errors.append(f"{female['name']} is not a female animal.")
    if not _same(male["species"], female["species"]):
        errors.append(f"Both animals must be the same species "
                      f"({male['name']}: {male['species']}, {female['name']}: {female['species']}).")
    for a in (male, female):
        if a["life_status"] == "Deceased":
            errors.append(f"{a['name']} is marked Deceased.")
    status = data.get("status")
    offspring = int(data["offspring"]) if data.get("offspring") else 0
    if offspring > 0 and status != "Delivered":
        errors.append("Offspring Count can only be entered when the status is Delivered.")
    if rid and status != "Delivered":
        n = db.execute("SELECT COUNT(*) FROM animals WHERE breeding_id=?", (rid,)).fetchone()[0]
        if n:
            errors.append(f"{n} newborn(s) are already registered under this record, "
                          f"so its status must stay Delivered.")
    return errors


def validate_animal(data, bid=None):
    errors = []
    if data.get("life_status") == "Deceased":
        errors.append("To mark an animal as Deceased, record it on the Deaths page.")
    bdate = None
    if data.get("birth_date"):
        bdate = datetime.strptime(data["birth_date"], "%Y-%m-%d").date()
        if bdate > now_ist().date():
            errors.append("Birth Date cannot be in the future.")
    if bid:
        b = get_db().execute(
            "SELECT b.breed_date, fe.species AS mspecies FROM breeding b "
            "LEFT JOIN animals fe ON fe.id = b.female_id WHERE b.id=?", (bid,)).fetchone()
        if b:
            try:
                mating = datetime.strptime(b["breed_date"], "%Y-%m-%d").date()
                if bdate and bdate < mating:
                    errors.append(f"Birth Date cannot be before the mating date ({b['breed_date']}).")
            except (ValueError, TypeError):
                pass
            if b["mspecies"] and not _same(data.get("species"), b["mspecies"]):
                errors.append(f"A newborn must be the same species as its parents ({b['mspecies']}).")
    return errors


def validate_death(data):
    db = get_db()
    a = db.execute("SELECT name, life_status, birth_date FROM animals WHERE id=?",
                   (data.get("animal_id"),)).fetchone()
    if not a:
        return ["Selected animal does not exist."]
    if a["life_status"] == "Deceased":
        return [f"{a['name']} is already marked Deceased."]
    errors = []
    if data["death_date"] > now_ist().strftime("%Y-%m-%d"):
        errors.append("Date of Death cannot be in the future.")
    if a["birth_date"] and data["death_date"] < a["birth_date"]:
        errors.append(f"Date of Death cannot be before the birth date ({a['birth_date']}).")
    return errors


def latest_vet(db, animal_id):
    """The vet who most recently treated this animal (from Veterinary & Health), or None."""
    r = db.execute("SELECT vet_name FROM health WHERE animal_id=? "
                   "AND vet_name IS NOT NULL AND TRIM(vet_name) NOT IN ('', '—') "
                   "ORDER BY checkup_date DESC, id DESC LIMIT 1", (animal_id,)).fetchone()
    return r["vet_name"] if r else None


def death_info(db):
    """{animal_id: {vet, birth}} for living animals - used by the Deaths form to
    auto-fill the vet and limit the date picker."""
    info = {}
    for a in db.execute("SELECT id, birth_date FROM animals "
                        "WHERE COALESCE(life_status,'Alive') != 'Deceased'"):
        info[str(a["id"])] = {"vet": latest_vet(db, a["id"]) or "",
                              "birth": a["birth_date"] or ""}
    return info


def apply_death(db, data, death_id):
    """One death record updates three things:
       1) animal -> Deceased  2) a Veterinary & Health record  3) feeding schedules removed."""
    aid = data["animal_id"]
    db.execute("UPDATE animals SET life_status='Deceased' WHERE id=?", (aid,))
    cur = db.execute(
        "INSERT INTO health(animal_id, vet_name, diagnosis, treatment, checkup_date) "
        "VALUES(?,?,?,?,?)",
        (aid, data.get("vet_name") or "—", f"Death: {data['cause']}",
         "Death recorded", data["death_date"]))
    db.execute("UPDATE deaths SET health_id=? WHERE id=?", (cur.lastrowid, death_id))
    db.execute("DELETE FROM feeding_log WHERE feeding_id IN "
               "(SELECT id FROM feeding WHERE animal_id=?)", (aid,))
    db.execute("DELETE FROM feeding WHERE animal_id=?", (aid,))


def validate_expense(data):
    errors = []
    if float(data["amount"]) <= 0:
        errors.append("Amount must be more than zero.")
    if data["expense_date"] > now_ist().strftime("%Y-%m-%d"):
        errors.append("Expense date cannot be in the future.")
    return errors


def extra_validate(module, data, rid=None, bid=None):
    if module == "expenses":
        return validate_expense(data)
    if module == "deaths":
        return validate_death(data)
    if module == "feeding":
        return validate_feeding(data)
    if module == "breeding":
        return validate_breeding(data, rid)
    if module == "animals":
        return validate_animal(data, bid)
    if module == "staff":
        if data.get("role") == "Zookeeper" and data.get("feeding_group") not in GROUPS:
            return ["A Zookeeper needs a Feeding Group (Veg, Non-Veg or Both), not N/A."]
    return []


def newborn_context(db, raw_id):
    """Breeding record (must be Delivered) + parent details used to prefill a newborn."""
    row = db.execute(
        "SELECT b.id, b.breed_date, fe.name AS mother, fe.species AS species, "
        "fe.category AS cat, fe.kind AS kind, fe.diet AS mdiet, fe.enclosure_id AS enc, ma.name AS father, ma.diet AS fdiet "
        "FROM breeding b JOIN animals fe ON fe.id = b.female_id "
        "JOIN animals ma ON ma.id = b.male_id "
        "WHERE b.id=? AND b.status='Delivered'", (int(raw_id),)).fetchone()
    return dict(row) if row else None


def parents_text(db, bid):
    r = db.execute("SELECT ma.name AS f, fe.name AS m FROM breeding b "
                   "LEFT JOIN animals ma ON ma.id = b.male_id "
                   "LEFT JOIN animals fe ON fe.id = b.female_id WHERE b.id=?", (bid,)).fetchone()
    return f"{r['f'] or '?'} × {r['m'] or '?'}" if r else None


def inherit_care(db, baby_id, breeding_id):
    """A newborn gets the same veterinarian and the same feeding staff as its parents:
       * a Veterinary & Health checkup record using the mother's (else father's) latest vet
       * feeding schedules copied from the mother's (else father's) schedule - same staff
         and time. Food and quantity are left for the vet / keeper to fill in.
       Returns short messages describing what was done."""
    b = db.execute("SELECT male_id, female_id FROM breeding WHERE id=?", (breeding_id,)).fetchone()
    baby = db.execute("SELECT birth_date FROM animals WHERE id=?", (baby_id,)).fetchone()
    if not b or not baby:
        return []
    parents = [b["female_id"], b["male_id"]]
    notes = []

    if not db.execute("SELECT 1 FROM health WHERE animal_id=?", (baby_id,)).fetchone():
        vet = next((v for v in (latest_vet(db, p) for p in parents) if v), None)
        if vet:
            db.execute("INSERT INTO health(animal_id, vet_name, diagnosis, treatment, checkup_date) "
                       "VALUES(?,?,?,?,?)",
                       (baby_id, vet, "Newborn health check", "Initial checkup / vaccination",
                        baby["birth_date"] or now_ist().strftime("%Y-%m-%d")))
            notes.append(f"Veterinarian {vet} (same as the parents) was assigned.")
        else:
            notes.append("No veterinarian was found in the parents' health records - "
                         "please add a health checkup.")

    if not db.execute("SELECT 1 FROM feeding WHERE animal_id=?", (baby_id,)).fetchone():
        rows = []
        for p in parents:
            rows = db.execute("SELECT staff_id, feed_time FROM feeding WHERE animal_id=? "
                              "ORDER BY feed_time", (p,)).fetchall()
            if rows:
                break
        names = []
        for r in rows:
            if validate_feeding({"animal_id": baby_id, "staff_id": r["staff_id"]}, db):
                continue                      # that keeper cannot feed this newborn's diet
            db.execute("INSERT INTO feeding(animal_id, food, quantity_kg, feed_time, staff_id) "
                       "VALUES(?,?,?,?,?)",
                       (baby_id, "Newborn feed (update)", None, r["feed_time"], r["staff_id"]))
            s = db.execute("SELECT name FROM staff WHERE id=?", (r["staff_id"],)).fetchone()
            if s and s["name"] not in names:
                names.append(s["name"])
        if names:
            notes.append(f"Feeding staff {', '.join(names)} (same as the parents) was assigned - "
                         f"please set the food and quantity in Feeding Schedule.")
        else:
            notes.append("No suitable feeding schedule was found on the parents - "
                         "please add one in Feeding Schedule.")

    db.execute("UPDATE animals SET care_copied=1 WHERE id=?", (baby_id,))
    return notes


def sync_offspring(db, bid):
    """Keep the breeding record's Offspring Count >= number of registered newborns."""
    n = db.execute("SELECT COUNT(*) FROM animals WHERE breeding_id=?", (bid,)).fetchone()[0]
    db.execute("UPDATE breeding SET offspring=? WHERE id=? AND COALESCE(offspring,0) < ?",
               (n, bid, n))


@app.route("/<module>")
@login_required
def list_view(module):
    m = get_module(module)
    if not can_view(module):
        return deny(module)
    db = get_db()
    q = request.args.get("q", "").strip()
    cols = [f[0] for f in m["fields"]]
    cat = request.args.get("category", "") if module == "animals" else ""
    if cat not in CATEGORIES:
        cat = ""
    kind = request.args.get("kind", "") if cat else ""
    if kind not in KINDS:
        kind = ""
    sql = f"SELECT * FROM {module}"
    where, params = [], []
    if q:
        where.append("(" + " OR ".join(f"CAST({c} AS TEXT) LIKE ?" for c in cols) + ")")
        params = [f"%{q}%"] * len(cols)
    if cat:
        where.append("category=?")
        params.append(cat)
    if kind:
        where.append("kind=?")
        params.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    rows = db.execute(sql + " ORDER BY id DESC", params).fetchall()
    cat_counts = {}
    if module == "animals":
        cat_counts = {c: {k: db.execute("SELECT COUNT(*) FROM animals WHERE category=? AND kind=?",
                                        (c, k)).fetchone()[0] for k in KINDS} for c in CATEGORIES}

    opts = ref_options(m)
    lookup = {col: dict(opts[col]) for col, _, t, _ in m["fields"] if t == "ref"}
    exp_cats, exp_cat = [], ""
    if module == "expenses":
        exp_cat = request.args.get("category", "")
        exp_cats = [dict(r) for r in db.execute(
            "SELECT category, COUNT(*) n, COALESCE(SUM(amount),0) amt FROM expenses "
            "GROUP BY category ORDER BY amt DESC")]
        if exp_cat:
            rows = [r for r in rows if r["category"] == exp_cat]

    now = now_ist()
    now_min = now.hour * 60 + now.minute
    my_staff = session.get("staff_id")
    logs, kids, parents = {}, {}, {}
    if module == "feeding":
        logs = {r["feeding_id"]: r for r in db.execute(
            "SELECT l.feeding_id, l.served_at, s.name AS who FROM feeding_log l "
            "LEFT JOIN staff s ON s.id = l.staff_id WHERE l.log_date=?",
            (now.strftime("%Y-%m-%d"),))}
    if module == "breeding":
        for a in db.execute("SELECT id, name, breeding_id FROM animals "
                            "WHERE breeding_id IS NOT NULL ORDER BY id"):
            kids.setdefault(a["breeding_id"], []).append({"id": a["id"], "name": a["name"]})
    if module == "animals":
        for b in db.execute("SELECT b.id, ma.name AS f, fe.name AS m FROM breeding b "
                            "LEFT JOIN animals ma ON ma.id = b.male_id "
                            "LEFT JOIN animals fe ON fe.id = b.female_id"):
            parents[b["id"]] = f"{b['f'] or '?'} × {b['m'] or '?'}"

    display = []
    for r in rows:
        vals = []
        for col, _, ftype, _ in m["fields"]:
            v = r[col]
            if ftype == "ref":
                v = lookup[col].get(v, "—")
            elif ftype == "time":
                v = fmt_time(v)
            elif module == "animals" and col == "age" and r["birth_date"]:
                v = human_age(r["birth_date"], now.date()) or v
            if v is None or v == "":
                v = "—"
            vals.append(v)
        entry = {"id": r["id"], "values": vals,
                 "image": r["image"] if m.get("image") else None}
        if module == "feeding":
            log = logs.get(r["id"])
            if log:
                entry.update(status="served", served_at=fmt_time(log["served_at"]),
                             served_by=log["who"])
            else:
                t = parse_time(r["feed_time"])
                late = t is not None and t.hour * 60 + t.minute < now_min
                entry["status"] = "overdue" if late else "pending"
                entry["can_serve"] = my_staff is not None and my_staff == r["staff_id"]
        if module == "animals":
            entry["parents"] = parents.get(r["breeding_id"]) if r["breeding_id"] else None
            entry["muted"] = r["life_status"] == "Deceased"
        if module == "breeding":
            k = kids.get(r["id"], [])
            entry["newborns"] = k
            delivered = r["status"] == "Delivered"
            entry["unregistered"] = max((r["offspring"] or 0) - len(k), 0) if delivered else 0
            entry["can_add_newborn"] = delivered
        display.append(entry)

    now_text = f"{now.strftime('%d %b %Y')}, {fmt_time(now.strftime('%H:%M'))} IST"
    return render_template("list.html", m=m, module=module, rows=display, q=q,
                           can_write=can_write(module), is_admin=session["role"] == "admin",
                           now_text=now_text, cat=cat, kind=kind, cat_counts=cat_counts,
                           categories=CATEGORIES, kinds=KINDS,
                           exp_cats=exp_cats, exp_cat=exp_cat)


@app.route("/feeding/serve/<int:rid>", methods=["POST"])
@login_required
def serve_feeding(rid):
    """The assigned zookeeper marks today's feeding as served."""
    db = get_db()
    nxt = request.form.get("next", "")
    back = redirect(nxt if nxt.startswith("/") and not nxt.startswith("//")
                    else url_for("list_view", module="feeding"))
    row = db.execute("SELECT * FROM feeding WHERE id=?", (rid,)).fetchone()
    if not row:
        abort(404)
    my_staff = session.get("staff_id")
    if my_staff is None or my_staff != row["staff_id"]:
        flash("Only the assigned staff member can mark this feeding as served.", "error")
        return back
    errs = validate_feeding(dict(row))
    if errs:
        flash(errs[0], "error")
        return back
    now = now_ist()
    cur = db.execute(
        "INSERT OR IGNORE INTO feeding_log(feeding_id, log_date, served_at, staff_id) "
        "VALUES(?,?,?,?)",
        (rid, now.strftime("%Y-%m-%d"), now.strftime("%H:%M:%S"), my_staff))
    db.commit()
    if cur.rowcount:
        flash(f"Marked as served at {fmt_time(now.strftime('%H:%M'))}.", "success")
    else:
        flash("This feeding was already marked as served today.", "error")
    return back


# Fields that can't be changed once they have a value (a blank one can still be filled in).
LOCKED_ON_EDIT = {"animals": {"name", "species", "category", "diet", "enclosure_id"},
                  "enclosures": {"name", "type"},
                  "health": {"animal_id"},
                  "feeding": {"animal_id"},
                  "inventory": {"item_name"},
                  "transfers": {"animal_id"}}


def locked_values(module, row):
    """{column: current value} for the fields that are locked on this record."""
    return {c: row[c] for c in LOCKED_ON_EDIT.get(module, ())
            if row[c] not in (None, "")}


PHONE_RE = re.compile(r"[6-9]\d{9}")


def clean_phone(v):
    """Strips spaces, dashes and a leading +91 so 98765 43210 and +91-9876543210 both work."""
    v = re.sub(r"[\s\-]", "", v or "")
    return re.sub(r"^\+?91(?=\d{10}$)", "", v)


def collect(m, fixed=None):
    data, errors = {}, []
    optional = m.get("optional", ())
    for col, label, ftype, extra in m["fields"]:
        if fixed and col in fixed:            # locked field: always keep the saved value
            data[col] = fixed[col]
            continue
        v = request.form.get(col, "").strip()
        if not v:
            if col in optional:
                data[col] = None          # blank optional field = cleared
            else:
                errors.append(f"{label} is required.")
            continue
        if ftype in ("int", "ref") and not v.isdigit():
            errors.append(f"{label} must be a whole number.")
        elif ftype == "real":
            try:
                float(v)
            except ValueError:
                errors.append(f"{label} must be a number.")
        elif ftype == "date":
            try:
                datetime.strptime(v, "%Y-%m-%d")
            except ValueError:
                errors.append(f"{label} must be a valid date.")
        elif ftype == "time":
            t = parse_time(v)
            if t is None:
                errors.append(f"{label} must be a valid time.")
            else:
                v = t.strftime("%H:%M")          # always stored as 24h HH:MM
        elif ftype == "phone":
            v = clean_phone(v)
            if not PHONE_RE.fullmatch(v):
                errors.append(f"{label} must be 10 digits and start with 6, 7, 8 or 9.")
        elif ftype == "choice" and v not in extra:
            errors.append(f"{label} has an invalid value.")
        data[col] = v
    # Only a Zookeeper has a feeding group; everyone else is automatically N/A
    if any(c == "feeding_group" for c, *_ in m["fields"]):
        role = data.get("role") or request.form.get("role", "")
        if role and role != "Zookeeper":
            data["feeding_group"] = "N/A"
            errors = [e for e in errors if not e.startswith("Feeding Group")]
    return data, errors

def build_fields(m, values=None, fixed=None):
    opts = ref_options(m, form=True)
    optional, defaults = m.get("optional", ()), m.get("defaults", {})
    out = []
    for col, label, ftype, extra in m["fields"]:
        options = opts.get(col) if ftype == "ref" else (
            [(o, o) for o in extra] if ftype == "choice" else None)
        locked = bool(fixed) and col in fixed
        v = fixed[col] if locked else (values or {}).get(col)
        if v is None or v == "":
            v = defaults.get(col, "")
        shown = v
        if locked and options:                # show the name, not the id, for a dropdown
            shown = next((t for val, t in options if str(val) == str(v)), v)
        out.append({"key": col, "label": label, "type": ftype, "options": options,
                    "value": v, "optional": col in optional,
                    "locked": locked, "display": shown})
    return out

@app.route("/<module>/add", methods=["GET", "POST"])
@login_required
def add(module):
    m = get_module(module)
    # staff may add an animal only as a newborn from a Breeding record
    newborn_only = (module == "animals" and session.get("role") == "staff"
                    and request.values.get("breeding_id", "").isdigit())
    if not can_write(module) and not newborn_only:
        if session.get("role") == "staff":
            return deny(module)
        abort(403)
    db = get_db()

    # "+ Newborn" mode:  /animals/add?breeding_id=7
    bid, ctx = None, None
    if module == "animals":
        raw = request.values.get("breeding_id", "")
        if raw:
            ctx = newborn_context(db, raw) if raw.isdigit() else None
            if not ctx:
                flash("Newborns can only be added to a breeding record with status Delivered.",
                      "error")
                return redirect(url_for("list_view", module="breeding"))
            bid = ctx["id"]

    values = {}
    if request.method == "GET" and ctx:        # prefill from the parents
        values = {"species": ctx["species"], "category": ctx["cat"] or "", "kind": ctx["kind"] or "", "age": 0,
                  "birth_date": now_ist().strftime("%Y-%m-%d"),
                  "diet": ctx["mdiet"] or ctx["fdiet"] or "",
                  "health_status": "Healthy", "life_status": "Alive",
                  "enclosure_id": ctx["enc"] or ""}

    if request.method == "POST":
        values, errors = collect(m)
        fix_age(module, values)
        if module == "deaths" and not errors:
            # the vet is never typed: it always comes from the animal's health records
            values["vet_name"] = latest_vet(db, values["animal_id"])
        if not errors:
            errors += extra_validate(module, values, bid=bid)
        img = None
        if m.get("image"):
            img = save_image(request.files.get("image"))
            if img is False:
                errors.append("Invalid file. Please upload a real image (PNG, JPG, GIF or WEBP).")
                img = None
        if errors:
            remove_image(img)
            for e in errors:
                flash(e, "error")
            values = request.form
        else:
            if img:
                values["image"] = img
            if bid:
                values["breeding_id"] = bid
            cols = list(values)
            cur = db.execute(
                f"INSERT INTO {module}({','.join(cols)}) VALUES({','.join('?'*len(cols))})",
                list(values.values()))
            msg = "Record added."
            if module == "deaths":
                apply_death(db, values, cur.lastrowid)
                msg = ("Death recorded. The animal is marked Deceased, a health record was added "
                       "and its feeding schedules were removed.")
            db.commit()
            if module == "staff":
                u = ensure_staff_login(db, cur.lastrowid)
                if u:
                    db.commit()
                    msg += f" Login created - username: {u}, password: {DEFAULT_STAFF_PASSWORD}"
            if bid:
                sync_offspring(db, bid)
                notes = inherit_care(db, cur.lastrowid, bid)
                db.commit()
                flash(f"Newborn added to {ctx['father']} × {ctx['mother']}'s breeding record. "
                      + " ".join(notes), "success")
                return redirect(url_for("list_view", module="breeding"))
            flash(msg, "success")
            return redirect(url_for("list_view", module=module))
    return render_template("form.html", m=m, module=module, mode="Add",
                           fields=build_fields(m, values), current_image=None,
                           breeding_id=bid,
                           newborn_of=f"{ctx['father']} × {ctx['mother']}" if ctx else None,
                           death_info=death_info(db) if module == "deaths" else None,
                           ticket_prices=TICKET_PRICES if module == "tickets" else None,
                           today=now_ist().strftime("%Y-%m-%d"))

@app.route("/<module>/edit/<int:rid>", methods=["GET", "POST"])
@login_required
def edit(module, rid):
    m = get_module(module)
    if not can_write(module):
        if session.get("role") == "staff":
            return deny(module)
        abort(403)
    if module == "deaths":
        flash("Death records cannot be edited. Ask an admin to delete it and add a new one.",
              "error")
        return redirect(url_for("list_view", module="deaths"))
    if module == "expenses":
        flash("Expenses cannot be edited once they are added - they are the zoo's permanent "
              "accounts record.", "error")
        return redirect(url_for("list_view", module="expenses"))
    db = get_db()
    row = db.execute(f"SELECT * FROM {module} WHERE id=?", (rid,)).fetchone()
    if not row:
        abort(404)
    if module == "animals" and row["life_status"] == "Deceased":
        flash(f"{row['name']} is Deceased. Deceased animals cannot be edited.", "error")
        return redirect(url_for("list_view", module="animals"))
    if module == "tickets" and row["booking_id"]:
        flash("This ticket belongs to an online booking. The visitor cancels it from "
              "My Bookings, so it cannot be edited here.", "error")
        return redirect(url_for("list_view", module="tickets"))
    old_image = row["image"] if m.get("image") else None
    bid = row["breeding_id"] if module == "animals" else None
    values = dict(row)
    fixed = locked_values(module, row)
    if request.method == "POST":
        data, errors = collect(m, fixed)
        fix_age(module, data)
        if not errors:
            errors += extra_validate(module, data, rid=rid, bid=bid)
        img = None
        if m.get("image"):
            img = save_image(request.files.get("image"))
            if img is False:
                errors.append("Invalid file. Please upload a real image (PNG, JPG, GIF or WEBP).")
                img = None
        if errors:
            remove_image(img)
            for e in errors:
                flash(e, "error")
            values = request.form
        else:
            if img:
                data["image"] = img
                remove_image(old_image)      # delete the replaced photo
            sets = ", ".join(f"{c}=?" for c in data)
            db.execute(f"UPDATE {module} SET {sets} WHERE id=?", list(data.values()) + [rid])
            db.commit()
            msg = "Record updated."
            if module == "staff":
                u = ensure_staff_login(db, rid)
                if u:
                    db.commit()
                    msg += f" Login created - username: {u}, password: {DEFAULT_STAFF_PASSWORD}"
            flash(msg, "success")
            return redirect(url_for("list_view", module=module))
    return render_template("form.html", m=m, module=module, mode="Edit",
                           fields=build_fields(m, values, fixed), current_image=old_image,
                           breeding_id=None,
                           newborn_of=parents_text(db, bid) if bid else None,
                           death_info=None,
                           ticket_prices=TICKET_PRICES if module == "tickets" else None,
                           today=now_ist().strftime("%Y-%m-%d"))

@app.route("/<module>/delete/<int:rid>", methods=["POST"])
@login_required
def delete(module, rid):
    m = get_module(module)
    if session.get("role") != "admin":
        abort(403)
    if module == "expenses":
        flash("Expenses cannot be deleted - they are the zoo's permanent accounts record.", "error")
        return redirect(url_for("list_view", module="expenses"))
    db = get_db()
    if module == "tickets":
        t = db.execute("SELECT booking_id FROM tickets WHERE id=?", (rid,)).fetchone()
        if t and t["booking_id"]:
            flash("This ticket belongs to an online booking and cannot be deleted here.", "error")
            return redirect(url_for("list_view", module="tickets"))
    if module == "animals":
        a = db.execute("SELECT name, life_status FROM animals WHERE id=?", (rid,)).fetchone()
        if a and a["life_status"] == "Deceased":
            flash(f"{a['name']} is Deceased. Deceased animals cannot be deleted - "
                  f"their record is kept as history.", "error")
            return redirect(url_for("list_view", module="animals"))
    if module == "breeding":
        n = db.execute("SELECT COUNT(*) FROM animals WHERE breeding_id=?", (rid,)).fetchone()[0]
        if n:
            flash(f"Cannot delete: {n} newborn(s) are linked to this breeding record. "
                  f"Remove them from Animals first.", "error")
            return redirect(url_for("list_view", module=module))
    if module == "deaths":
        d = db.execute("SELECT animal_id, health_id FROM deaths WHERE id=?", (rid,)).fetchone()
        if d:
            db.execute("UPDATE animals SET life_status='Alive' WHERE id=?", (d["animal_id"],))
            if d["health_id"]:
                db.execute("DELETE FROM health WHERE id=?", (d["health_id"],))
    if m.get("image"):
        row = db.execute(f"SELECT image FROM {module} WHERE id=?", (rid,)).fetchone()
        if row:
            remove_image(row["image"])
    if module == "feeding":
        db.execute("DELETE FROM feeding_log WHERE feeding_id=?", (rid,))
    if module == "staff":
        db.execute("DELETE FROM users WHERE staff_id=?", (rid,))
    db.execute(f"DELETE FROM {module} WHERE id=?", (rid,))
    db.commit()
    flash("Record deleted.", "success")
    return redirect(url_for("list_view", module=module))

# ======================================================================
#  Zoo timings, visitor accounts, online booking and favourites
# ======================================================================
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
MAX_PER_BOOKING = 10                      # most tickets in one booking
TICKET_KEYS = [("adult", "Adult"), ("child", "Child"), ("senior", "Senior"), ("student", "Student")]


def parse_date(v):
    try:
        return datetime.strptime(str(v), "%Y-%m-%d").date()
    except ValueError:
        return None


def minutes(t):
    return t.hour * 60 + t.minute


def setting(db, key, default):
    r = db.execute("SELECT value FROM zoo_settings WHERE key=?", (key,)).fetchone()
    try:
        return int(r["value"]) if r else default
    except (ValueError, TypeError):
        return default


def zoo_status(db, d):
    """Is the zoo open on date d?  A special closure beats the weekly timetable."""
    c = db.execute("SELECT reason FROM zoo_closures WHERE closure_date=?", (d.isoformat(),)).fetchone()
    if c:
        return {"open": False, "open_time": None, "close_time": None,
                "reason": c["reason"] or "Closed for the day"}
    h = db.execute("SELECT * FROM zoo_hours WHERE weekday=?", (d.weekday(),)).fetchone()
    if not h or h["is_closed"] or not h["open_time"] or not h["close_time"]:
        return {"open": False, "open_time": None, "close_time": None,
                "reason": f"Closed every {WEEKDAYS[d.weekday()]}"}
    return {"open": True, "open_time": h["open_time"], "close_time": h["close_time"], "reason": ""}


def zoo_now(db):
    """Text for the little status chip in the page header."""
    now = now_ist()
    st = zoo_status(db, now.date())
    if not st["open"]:
        return {"state": "closed", "text": "Zoo closed today"}
    o, c, m = parse_time(st["open_time"]), parse_time(st["close_time"]), minutes(now)
    if m < minutes(o):
        return {"state": "soon", "text": f"Opens today at {fmt_time(st['open_time'])}"}
    if m < minutes(c):
        return {"state": "open", "text": f"Zoo open now · closes {fmt_time(st['close_time'])}"}
    return {"state": "closed", "text": "Zoo closed for today"}


def remaining_capacity(db, d):
    cap = setting(db, "daily_capacity", 500)
    used = db.execute("SELECT COUNT(*) FROM tickets WHERE issue_date=?", (d.isoformat(),)).fetchone()[0]
    return max(cap - used, 0), cap


def bookable(db, d):
    """None if tickets can be booked for date d, otherwise the reason why not."""
    now = now_ist()
    today = now.date()
    if d < today:
        return "You cannot book a date that has already passed."
    days = setting(db, "advance_days", 30)
    if d > today + timedelta(days=days):
        return f"Tickets can be booked only up to {days} days ahead."
    st = zoo_status(db, d)
    if not st["open"]:
        return f"The zoo is closed on {fmt_date(d.isoformat())} ({st['reason']})."
    if d == today and minutes(now) >= minutes(parse_time(st["close_time"])):
        return "The zoo has already closed for today."
    return None


def animal_presence(db, ctx, a, d, st):
    """(is_present, note) for one animal on date d."""
    ds = d.isoformat()
    died = ctx["deaths"].get(a["id"])
    if (died and died <= ds) or (a["life_status"] == "Deceased" and not died):
        return False, "Passed away"
    if a["birth_date"] and a["birth_date"] > ds:
        return False, "Not born yet"
    t = db.execute("SELECT to_place FROM transfers WHERE animal_id=? AND transfer_date<=? "
                   "ORDER BY transfer_date DESC, id DESC LIMIT 1", (a["id"], ds)).fetchone()
    if t and t["to_place"] and t["to_place"].strip().lower() not in ctx["enclosures"]:
        return False, f"Moved to {t['to_place']}"
    if not st["open"]:
        return False, "Zoo closed"
    if a["health_status"] in ("Under Treatment", "Critical"):
        return True, "May be resting off-display (under care)"
    return True, ""


def presence_ctx(db):
    rows = db.execute("SELECT animal_id, death_date, cause FROM deaths").fetchall()
    return {"deaths": {r["animal_id"]: r["death_date"] for r in rows},
            "causes": {r["animal_id"]: r["cause"] for r in rows},
            "enclosures": {(r["name"] or "").strip().lower()
                           for r in db.execute("SELECT name FROM enclosures")}}


def recent_deaths(db, days=30):
    """Animals that died in the last `days` days, newest first (shown to every role)."""
    since = (now_ist().date() - timedelta(days=days)).isoformat()
    return db.execute("SELECT d.death_date, d.cause, a.id, a.name, a.species FROM deaths d "
                      "JOIN animals a ON a.id = d.animal_id WHERE d.death_date>=? "
                      "ORDER BY d.death_date DESC, d.id DESC", (since,)).fetchall()


def favourite_rows(db, uid):
    return db.execute("SELECT a.id, a.name, a.species, a.image, a.birth_date, a.life_status, "
                      "a.health_status FROM favourites f JOIN animals a ON a.id = f.animal_id "
                      "WHERE f.user_id=? ORDER BY a.name", (uid,)).fetchall()


def day_info(db, d, uid=None):
    """Everything the pages need to know about one day."""
    st = zoo_status(db, d)
    rem, cap = remaining_capacity(db, d)
    err = bookable(db, d)
    info = {"date": d.isoformat(), "label": fmt_date(d.isoformat()), "open": st["open"],
            "open_time": fmt_time(st["open_time"]) if st["open"] else "",
            "close_time": fmt_time(st["close_time"]) if st["open"] else "",
            "reason": st["reason"], "remaining": rem, "capacity": cap,
            "can_book": err is None and rem > 0,
            "message": err or ("This day is fully booked." if rem <= 0 else ""),
            "favourites": []}
    if uid:
        ctx = presence_ctx(db)
        for a in favourite_rows(db, uid):
            ok, note = animal_presence(db, ctx, a, d, st)
            died, text = note == "Passed away", ""
            if died:
                dd, cause = ctx["deaths"].get(a["id"]), ctx["causes"].get(a["id"])
                text = ("Passed away" + (f" on {fmt_date(dd)}" if dd else "") +
                        (f" – {cause}" if cause else " – reason not recorded"))
            info["favourites"].append({"id": a["id"], "name": a["name"], "species": a["species"],
                                       "present": ok, "note": note, "died": died,
                                       "died_text": text, "health": a["health_status"] or ""})
    return info


def week_strip(db, n):
    today, out = now_ist().date(), []
    for i in range(n):
        d = today + timedelta(days=i)
        st = zoo_status(db, d)
        out.append({"date": d.isoformat(), "label": fmt_date(d.isoformat()), "open": st["open"],
                    "today": i == 0, "reason": st["reason"],
                    "hours": f"{fmt_time(st['open_time'])} – {fmt_time(st['close_time'])}" if st["open"] else ""})
    return out


def pay_deadline(r):
    """'HH:MM' by which an online booking must be paid."""
    t = datetime.strptime(r["booked_at"], "%Y-%m-%d %H:%M") + timedelta(minutes=PAY_WINDOW_MIN)
    return t.strftime("%H:%M")


def payment_view(r, today):
    """(label, css class, can_pay) describing a booking's payment."""
    method, ps = r["pay_method"] or "Offline", r["pay_status"] or "Pending"
    if r["status"] != "Booked":
        if ps == "Refunded":
            return "Refunded", "wait", False
        return "—", "grey", False
    if ps == "Paid":
        return ("Paid online" if method == "Online" else "Paid at entrance"), "ok", False
    can_pay = r["visit_date"] >= today.isoformat()
    if method == "Online":
        return f"Payment due (by {fmt_time(pay_deadline(r))})", "late", can_pay
    return "Pay at entrance", "wait", can_pay


def booking_view(r, today):
    status = r["status"]
    if status == "Booked" and r["visit_date"] < today.isoformat():
        status = "Completed"
    label, css, can_pay = payment_view(r, today)
    return {"id": r["id"], "code": r["code"], "visit_date": r["visit_date"],
            "items": ", ".join(f"{r[k]} {label_}" for k, label_ in TICKET_KEYS if r[k]),
            "total": r["total"], "status": status, "booked_at": r["booked_at"],
            "can_cancel": r["status"] == "Booked" and r["visit_date"] > today.isoformat(),
            "pay_label": label, "pay_css": css, "can_pay": can_pay,
            "pay_method": r["pay_method"] or "Offline", "pay_status": r["pay_status"] or "Pending",
            "pay_ref": r["pay_ref"] or "", "pay_via": r["pay_via"] or "",
            "paid_at": r["paid_at"] or "",
            "can_mark_paid": r["status"] == "Booked" and (r["pay_status"] or "Pending") == "Pending"
                             and r["visit_date"] <= today.isoformat(),
            "can_receipt": (r["pay_status"] or "") == "Paid" and r["status"] == "Booked"}


def cancel_booking(db, b, status):
    # money already paid online goes back; an unpaid booking simply needs no payment
    if (b["pay_status"] or "Pending") == "Paid" and (b["pay_method"] or "") == "Online":
        db.execute("UPDATE bookings SET pay_status='Refunded' WHERE id=?", (b["id"],))
    else:
        db.execute("UPDATE bookings SET pay_status='Not required' WHERE id=?", (b["id"],))
    vids = [r[0] for r in db.execute("SELECT DISTINCT visitor_id FROM tickets WHERE booking_id=?",
                                     (b["id"],)).fetchall()]
    db.execute("DELETE FROM tickets WHERE booking_id=?", (b["id"],))
    for v in vids:
        db.execute("DELETE FROM visitors WHERE id=?", (v,))
    db.execute("UPDATE bookings SET status=? WHERE id=?", (status, b["id"]))


def cancel_closed_bookings(db):
    """After timings change: cancel upcoming bookings that now fall on a closed day."""
    n = 0
    for b in db.execute("SELECT * FROM bookings WHERE status='Booked' AND visit_date>=?",
                        (now_ist().date().isoformat(),)).fetchall():
        d = parse_date(b["visit_date"])
        if d and not zoo_status(db, d)["open"]:
            cancel_booking(db, b, "Cancelled (zoo closed)")
            n += 1
    return n


def user_only(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if session.get("role") != "user":
            flash("That page is for visitor accounts.", "error")
            return redirect(url_for("dashboard"))
        return f(*a, **kw)
    return wrapper


def timings_editor(f):
    """Only the manager (management login) may change the zoo timings. Admin can only view."""
    @wraps(f)
    def wrapper(*a, **kw):
        if session.get("role") != "management":
            flash("Only the manager can change the zoo timings.", "error")
            return redirect(url_for("zoo_timings"))
        return f(*a, **kw)
    return wrapper


# ---------------- Visitor sign-up ----------------
@app.route("/register", methods=["GET", "POST"])
def register():
    if "user" in session:
        return redirect(url_for("dashboard"))
    form = {"full_name": "", "username": "", "phone": ""}
    if request.method == "POST":
        full = " ".join(request.form.get("full_name", "").split())
        username = request.form.get("username", "").strip().lower()
        phone = re.sub(r"[\s\-]", "", request.form.get("phone", ""))
        phone = re.sub(r"^\+?91(?=\d{10}$)", "", phone)
        pw, pw2 = request.form.get("password", ""), request.form.get("confirm", "")
        form = {"full_name": full, "username": username, "phone": phone}
        errors = []
        if not 2 <= len(full) <= 60:
            errors.append("Please enter your full name.")
        if not re.fullmatch(r"[a-z0-9._]{3,30}", username):
            errors.append("Username must be 3-30 letters, numbers, dots or underscores.")
        if not PHONE_RE.fullmatch(phone):
            errors.append("Phone number must be 10 digits and start with 6, 7, 8 or 9.")
        if len(pw) < 6:
            errors.append("Password must be at least 6 characters.")
        elif pw != pw2:
            errors.append("The two passwords do not match.")
        db = get_db()
        if not errors and db.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            errors.append("That username is already taken. Please choose another.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            cur = db.execute("INSERT INTO users(username,password,role,full_name,phone) "
                             "VALUES(?,?,?,?,?)",
                             (username, generate_password_hash(pw), "user", full, phone))
            db.commit()
            session["user"], session["role"] = username, "user"
            session["staff_id"], session["user_id"] = None, cur.lastrowid
            flash(f"Welcome, {full}! Your account is ready.", "success")
            return redirect(url_for("dashboard"))
    return render_template("register.html", form=form, open_form=True, open_label="Register")


# ---------------- Visitor pages ----------------
def user_home(db):
    today, uid = now_ist().date(), session["user_id"]
    rows = db.execute("SELECT * FROM bookings WHERE user_id=? AND status='Booked' AND visit_date>=? "
                      "ORDER BY visit_date, id LIMIT 3", (uid, today.isoformat())).fetchall()
    return render_template("user_home.html", info=day_info(db, today, uid),
                           losses=recent_deaths(db),
                           week=week_strip(db, 7),
                           upcoming=[booking_view(r, today) for r in rows])


@app.route("/api/day")
@login_required
def api_day():
    d = parse_date(request.args.get("date", ""))
    if not d:
        return jsonify(error="Invalid date"), 400
    uid = session.get("user_id") if session.get("role") == "user" else None
    return jsonify(day_info(get_db(), d, uid))


@app.route("/book", methods=["GET", "POST"])
@login_required
@user_only
def book():
    db, today = get_db(), now_ist().date()
    days = setting(db, "advance_days", 30)
    prices = {label: TICKET_PRICES[label] for _, label in TICKET_KEYS}
    qty = {k: ("1" if k == "adult" else "0") for k, _ in TICKET_KEYS}
    chosen = None

    if request.method == "POST":
        chosen = request.form.get("visit_date", "")
        d, errors, counts = parse_date(chosen), [], {}
        for k, label in TICKET_KEYS:
            v = request.form.get("qty_" + k, "0").strip() or "0"
            qty[k] = v
            if not v.isdigit() or int(v) > MAX_PER_BOOKING:
                errors.append(f"{label} tickets must be a number from 0 to {MAX_PER_BOOKING}.")
            counts[k] = int(v) if v.isdigit() else 0
        total_qty = sum(counts.values())
        pay_method = request.form.get("pay_method", "Offline")
        counter = request.form.get("counter_mode", "Cash")
        if pay_method not in ("Online", "Offline"):
            errors.append("Please choose how you want to pay: online or at the entrance.")
        if counter not in ("Cash", "UPI"):
            errors.append("At the entrance you can pay by Cash or UPI - please choose one.")
        if not d:
            errors.append("Please choose a visit date.")
        if not errors:
            if total_qty == 0:
                errors.append("Please choose at least one ticket.")
            elif total_qty > MAX_PER_BOOKING:
                errors.append(f"You can book at most {MAX_PER_BOOKING} tickets at a time.")
        if not errors:
            err = bookable(db, d)
            rem, _ = remaining_capacity(db, d)
            if err:
                errors.append(err)
            elif total_qty > rem:
                errors.append(f"Only {rem} ticket(s) are left for {fmt_date(d.isoformat())}.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            u = db.execute("SELECT full_name, phone FROM users WHERE id=?",
                           (session["user_id"],)).fetchone()
            ds = d.isoformat()
            vid = db.execute("INSERT INTO visitors(name,phone,visit_date) VALUES(?,?,?)",
                             (u["full_name"] or session["user"], u["phone"] or "—", ds)).lastrowid
            code = "ZOO-" + uuid.uuid4().hex[:6].upper()
            while db.execute("SELECT 1 FROM bookings WHERE code=?", (code,)).fetchone():
                code = "ZOO-" + uuid.uuid4().hex[:6].upper()
            total = sum(TICKET_PRICES[label] * counts[k] for k, label in TICKET_KEYS)
            bid = db.execute(
                "INSERT INTO bookings(code,user_id,visit_date,adult,child,senior,student,total,"
                "status,booked_at,pay_method,pay_status,counter_mode) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (code, session["user_id"], ds, counts["adult"], counts["child"], counts["senior"],
                 counts["student"], total, "Booked",
                 now_ist().strftime("%Y-%m-%d %H:%M"), pay_method, "Pending", counter)).lastrowid
            mode = "Online" if pay_method == "Online" else counter
            for k, label in TICKET_KEYS:
                for _ in range(counts[k]):
                    db.execute("INSERT INTO tickets(visitor_id,ticket_type,price,issue_date,booking_id,"
                               "pay_mode) VALUES(?,?,?,?,?,?)",
                               (vid, label, TICKET_PRICES[label], ds, bid, mode))
            db.commit()
            if pay_method == "Online":
                flash(f"Almost done! Booking {code} is held for you. Please pay ₹{total:g} within "
                      f"{PAY_WINDOW_MIN} minutes or it will be released.", "success")
                return redirect(url_for("pay", bid=bid))
            flash(f"Booking confirmed! Your code is {code} for {fmt_date(ds)}. "
                  f"Total ₹{total:g}, payable at the entrance by {counter.lower()}.", "success")
            return redirect(url_for("my_bookings"))

    if not chosen:                       # first date that can actually be booked
        chosen = today.isoformat()
        for i in range(days + 1):
            d = today + timedelta(days=i)
            if bookable(db, d) is None and remaining_capacity(db, d)[0] > 0:
                chosen = d.isoformat()
                break
    return render_template("book.html", today=today.isoformat(),
                           max_date=(today + timedelta(days=days)).isoformat(),
                           chosen=chosen, qty=qty, prices=prices, ticket_keys=TICKET_KEYS,
                           pay_method=request.form.get("pay_method", "Offline"),
                           counter_mode=request.form.get("counter_mode", "Cash"),
                           pay_window=PAY_WINDOW_MIN,
                           max_per=MAX_PER_BOOKING,
                           info=day_info(db, parse_date(chosen) or today, session["user_id"]))


@app.route("/my-bookings")
@login_required
@user_only
def my_bookings():
    db, today = get_db(), now_ist().date()
    rows = db.execute("SELECT * FROM bookings WHERE user_id=? ORDER BY id DESC",
                      (session["user_id"],)).fetchall()
    given = {r["booking_id"]: r["rating"] for r in db.execute(
        "SELECT booking_id, rating FROM feedback WHERE user_id=?", (session["user_id"],))}
    out = []
    for r in rows:
        v = booking_view(r, today)
        v["rating"] = given.get(r["id"])
        v["can_feedback"] = r["id"] not in given and feedback_open(db, r)
        out.append(v)
    return render_template("my_bookings.html", bookings=out)


@app.route("/bookings/cancel/<int:bid>", methods=["POST"])
@login_required
@user_only
def cancel_my_booking(bid):
    db = get_db()
    b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=?",
                   (bid, session["user_id"])).fetchone()
    if not b:
        abort(404)
    if b["status"] != "Booked" or b["visit_date"] <= now_ist().date().isoformat():
        flash("This booking can no longer be cancelled. Bookings can be cancelled up to "
              "the day before the visit.", "error")
    else:
        cancel_booking(db, b, "Cancelled")
        db.commit()
        flash(f"Booking {b['code']} was cancelled.", "success")
    return redirect(url_for("my_bookings"))


# ---------------- Payments ----------------
# This is a DEMO payment screen: it checks what the visitor typed and records the payment, but it
# never contacts a bank, so no real money moves. To take real money, the "pay" page is where a
# payment gateway (Razorpay, PayU, Paytm...) would be connected.
@app.before_request
def release_unpaid_bookings():
    """An online booking that is not paid within PAY_WINDOW_MIN minutes is released."""
    if request.endpoint in (None, "static"):
        return
    try:
        db = get_db()
        cutoff = (now_ist() - timedelta(minutes=PAY_WINDOW_MIN)).strftime("%Y-%m-%d %H:%M")
        late = db.execute("SELECT * FROM bookings WHERE status='Booked' AND pay_method='Online' "
                          "AND pay_status='Pending' AND booked_at<?", (cutoff,)).fetchall()
        for b in late:
            cancel_booking(db, b, "Cancelled (payment not made)")
        if late:
            db.commit()
    except sqlite3.Error:
        pass


def luhn_ok(number):
    total = 0
    for i, ch in enumerate(reversed(number)):
        n = int(ch)
        if i % 2:
            n = n * 2 - 9 if n * 2 > 9 else n * 2
        total += n
    return total % 10 == 0


def own_booking(db, bid):
    b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=?",
                   (bid, session["user_id"])).fetchone()
    if not b:
        abort(404)
    return b


def qr_svg(text, scale=6):
    """A QR code as an inline SVG (made with the reportlab package that the PDF report already needs)."""
    from markupsafe import Markup
    try:
        from reportlab.graphics.barcode import qrencoder as qe
    except ImportError:
        return Markup("")
    qr = None
    for version in range(3, 12):
        try:
            qr = qe.QRCode(version, qe.QRErrorCorrectLevel.M)
            qr.addData(text)
            qr.make()
            break
        except Exception:
            qr = None
    if qr is None:
        return Markup("")
    n, q = qr.getModuleCount(), 4
    size = (n + 2 * q) * scale
    cells = "".join(f'<rect x="{(c + q) * scale}" y="{(r + q) * scale}" width="{scale}" height="{scale}"/>'
                    for r in range(n) for c in range(n) if qr.isDark(r, c))
    return Markup(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="{size}" '
                  f'height="{size}" role="img" shape-rendering="crispEdges" aria-label="UPI payment QR code">'
                  f'<rect width="{size}" height="{size}" fill="#fff"/><g fill="#000">{cells}</g></svg>')


@app.route("/pay/<int:bid>", methods=["GET", "POST"])
@login_required
@user_only
def pay(bid):
    db, today = get_db(), now_ist().date()
    b = own_booking(db, bid)
    back = redirect(url_for("payments"))
    if b["status"] != "Booked":
        flash("This booking is no longer active, so there is nothing to pay.", "error")
        return back
    if (b["pay_status"] or "Pending") == "Paid":
        flash("This booking is already paid.", "success")
        return back
    if b["visit_date"] < today.isoformat():
        flash("The visit date has passed.", "error")
        return back

    if request.method == "POST":
        ref = re.sub(r"\s", "", request.form.get("utr", ""))
        if not re.fullmatch(r"\d{12}", ref):
            flash("Enter the 12-digit UPI reference (UTR) number shown in your payment app after paying.",
                  "error")
        else:
            now = now_ist()
            db.execute("UPDATE bookings SET pay_method='Online', pay_status='Paid', pay_via=?, "
                       "pay_ref=?, paid_at=? WHERE id=?",
                       ("UPI (scanned QR)", ref, now.strftime("%Y-%m-%d %H:%M"), bid))
            db.execute("UPDATE tickets SET pay_mode='Online' WHERE booking_id=?", (bid,))
            db.commit()
            flash(f"Payment of ₹{b['total']:g} received. UPI reference {ref}. See you on "
                  f"{fmt_date(b['visit_date'])}!", "success")
            return redirect(url_for("receipt", bid=bid))
    deadline = pay_deadline(b) if (b["pay_method"] or "") == "Online" else None
    upi_link = (f"upi://pay?pa={ZOO_UPI_ID}&pn={ZOO_PAYEE.replace(' ', '%20')}&am={b['total']:g}"
                f"&cu=INR&tn={b['code']}")
    return render_template("pay.html", b=b, deadline=deadline, qr=qr_svg(upi_link),
                           upi_id=ZOO_UPI_ID, payee=ZOO_PAYEE, upi_link=upi_link)


@app.route("/pay/<int:bid>/offline", methods=["POST"])
@login_required
@user_only
def pay_offline(bid):
    db = get_db()
    b = own_booking(db, bid)
    how = request.form.get("counter_mode", "Cash")
    if how not in ("Cash", "UPI"):
        how = "Cash"
    if b["status"] == "Booked" and (b["pay_status"] or "Pending") == "Pending":
        db.execute("UPDATE bookings SET pay_method='Offline', counter_mode=? WHERE id=?", (how, bid))
        db.execute("UPDATE tickets SET pay_mode=? WHERE booking_id=?", (how, bid))
        db.commit()
        flash(f"Okay - pay ₹{b['total']:g} at the entrance by {how.lower()}. Show code {b['code']}.",
              "success")
    return redirect(url_for("payments"))


@app.route("/payments")
@login_required
@user_only
def payments():
    db, today = get_db(), now_ist().date()
    rows = db.execute("SELECT * FROM bookings WHERE user_id=? ORDER BY id DESC",
                      (session["user_id"],)).fetchall()
    paid = sum(r["total"] for r in rows if r["status"] == "Booked" and r["pay_status"] == "Paid")
    due = sum(r["total"] for r in rows if r["status"] == "Booked" and r["pay_status"] == "Pending"
              and r["visit_date"] >= today.isoformat())
    refunded = sum(r["total"] for r in rows if r["pay_status"] == "Refunded")
    return render_template("payments.html", bookings=[booking_view(r, today) for r in rows],
                           paid=paid, due=due, refunded=refunded, window=PAY_WINDOW_MIN)


@app.route("/receipt/<int:bid>")
@login_required
@user_only
def receipt(bid):
    db = get_db()
    b = own_booking(db, bid)
    if b["pay_status"] != "Paid" or b["status"] != "Booked":
        flash("A receipt is available once a booking is paid.", "error")
        return redirect(url_for("payments"))
    u = db.execute("SELECT full_name, phone, username FROM users WHERE id=?",
                   (session["user_id"],)).fetchone()
    return render_template("receipt.html", b=booking_view(b, now_ist().date()), u=u)


@app.route("/explore")
@login_required
@user_only
def explore():
    db, today = get_db(), now_ist().date()
    days = setting(db, "advance_days", 30)
    d = parse_date(request.args.get("date", "")) or today
    d = min(max(d, today), today + timedelta(days=days))
    q = request.args.get("q", "").strip()
    fav_only = request.args.get("fav") == "1"
    cat = request.args.get("category", "")
    kind = request.args.get("kind", "")
    sql = ("SELECT a.*, e.name AS enclosure FROM animals a "
           "LEFT JOIN enclosures e ON e.id = a.enclosure_id "
           "WHERE COALESCE(a.life_status,'Alive') != 'Deceased'")
    params = []
    if q:
        sql += " AND (a.name LIKE ? OR a.species LIKE ?)"
        params = [f"%{q}%"] * 2
    if cat in CATEGORIES:
        sql += " AND a.category=?"
        params.append(cat)
    if kind in KINDS:
        sql += " AND a.kind=?"
        params.append(kind)
    favs = {r[0] for r in db.execute("SELECT animal_id FROM favourites WHERE user_id=?",
                                     (session["user_id"],))}
    st, ctx, cards = zoo_status(db, d), presence_ctx(db), []
    for a in db.execute(sql + " ORDER BY a.name", params).fetchall():
        if fav_only and a["id"] not in favs:
            continue
        ok, note = animal_presence(db, ctx, a, d, st)
        cards.append({"id": a["id"], "name": a["name"], "species": a["species"], "image": a["image"],
                      "category": a["category"] or "Wild", "kind": a["kind"] or "Animal",
                      "enclosure": a["enclosure"] or "—", "enc_id": a["enclosure_id"], "fav": a["id"] in favs,
                      "present": ok, "note": note, "health": a["health_status"] or "Healthy"})
    health = {r[0] or "Healthy": r[1] for r in db.execute(
        "SELECT health_status, COUNT(*) FROM animals "
        "WHERE COALESCE(life_status,'Alive') != 'Deceased' GROUP BY health_status")}
    return render_template("explore.html", cards=cards, q=q, fav_only=fav_only, health=health,
                           cat=cat if cat in CATEGORIES else "", categories=CATEGORIES,
                           kind=kind if kind in KINDS else "", kinds=KINDS,
                           date=d.isoformat(), today=today.isoformat(),
                           max_date=(today + timedelta(days=days)).isoformat(),
                           info=day_info(db, d), back=request.full_path.rstrip("?"))


@app.route("/favourite/<int:aid>", methods=["POST"])
@login_required
@user_only
def toggle_favourite(aid):
    db, uid = get_db(), session["user_id"]
    a = db.execute("SELECT name FROM animals WHERE id=?", (aid,)).fetchone()
    if not a:
        abort(404)
    if db.execute("SELECT 1 FROM favourites WHERE user_id=? AND animal_id=?", (uid, aid)).fetchone():
        db.execute("DELETE FROM favourites WHERE user_id=? AND animal_id=?", (uid, aid))
        flash(f"{a['name']} removed from your favourites.", "success")
    else:
        db.execute("INSERT INTO favourites(user_id, animal_id) VALUES(?,?)", (uid, aid))
        flash(f"{a['name']} added to your favourites.", "success")
    db.commit()
    nxt = request.form.get("next", "")
    return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("explore"))


# ---------------- Visitor feedback ----------------
def feedback_open(db, b):
    """A visitor can give feedback once their visit has started (the visit day, after opening)."""
    if b["status"] != "Booked":
        return False
    now, d = now_ist(), parse_date(b["visit_date"])
    if not d or d > now.date():
        return False
    if d == now.date():
        st = zoo_status(db, d)
        return st["open"] and minutes(now) >= minutes(parse_time(st["open_time"]))
    return True


def staff_up(f):
    """admin, staff and management can read the feedback."""
    @wraps(f)
    def wrapper(*a, **kw):
        if session.get("role") not in ("admin", "staff", "management"):
            flash("You do not have access to that page.", "error")
            return redirect(url_for("dashboard"))
        return f(*a, **kw)
    return wrapper


def feedback_summary(db, days=None):
    sql, params = "FROM feedback", []
    if days:
        sql += " WHERE substr(created_at,1,10) >= ?"
        params.append((now_ist().date() - timedelta(days=days)).isoformat())
    r = db.execute("SELECT COUNT(*) n, AVG(rating) a, AVG(animals) an, AVG(cleanliness) c, "
                   "AVG(service) s " + sql, params).fetchone()
    return {"count": r["n"], "overall": r["a"] or 0, "animals": r["an"] or 0,
            "cleanliness": r["c"] or 0, "service": r["s"] or 0}


@app.route("/feedback/new/<int:bid>", methods=["GET", "POST"])
@login_required
@user_only
def give_feedback(bid):
    db = get_db()
    b = db.execute("SELECT * FROM bookings WHERE id=? AND user_id=?", (bid, session["user_id"])).fetchone()
    if not b:
        abort(404)
    if db.execute("SELECT 1 FROM feedback WHERE booking_id=?", (bid,)).fetchone():
        flash("You have already given feedback for this visit. Thank you!", "success")
        return redirect(url_for("my_bookings"))
    if not feedback_open(db, b):
        flash("You can give feedback once your visit has started.", "error")
        return redirect(url_for("my_bookings"))
    vals = {"rating": "", "animals": "", "cleanliness": "", "service": "", "comment": ""}
    if request.method == "POST":
        vals = {k: request.form.get(k, "").strip() for k in vals}
        vals["comment"] = request.form.get("comment", "").strip()
        bad = [lbl for k, lbl in (("rating", "Overall"), ("animals", "Animals"),
                                  ("cleanliness", "Cleanliness"), ("service", "Staff & service"))
               if vals[k] not in ("1", "2", "3", "4", "5")]
        if bad:
            flash("Please give a star rating (1-5) for: " + ", ".join(bad) + ".", "error")
        elif len(vals["comment"]) > 500:
            flash("Please keep your comment under 500 characters.", "error")
        else:
            db.execute("INSERT INTO feedback(booking_id,user_id,rating,animals,cleanliness,service,"
                       "comment,created_at) VALUES(?,?,?,?,?,?,?,?)",
                       (bid, session["user_id"], int(vals["rating"]), int(vals["animals"]),
                        int(vals["cleanliness"]), int(vals["service"]), vals["comment"],
                        now_ist().strftime("%Y-%m-%d %H:%M")))
            db.commit()
            flash("Thank you for your feedback!", "success")
            return redirect(url_for("my_bookings"))
    return render_template("feedback_form.html", b=booking_view(b, now_ist().date()), vals=vals)


@app.route("/feedback")
@login_required
@staff_up
def feedback_list():
    db = get_db()
    stars = request.args.get("stars", "")
    q = request.args.get("q", "").strip()
    sql = ("SELECT f.*, b.code, b.visit_date, u.full_name, u.username FROM feedback f "
           "JOIN bookings b ON b.id = f.booking_id LEFT JOIN users u ON u.id = f.user_id WHERE 1=1")
    params = []
    if stars in ("1", "2", "3", "4", "5"):
        sql += " AND f.rating=?"
        params.append(int(stars))
    if q:
        sql += " AND (f.comment LIKE ? OR u.full_name LIKE ? OR b.code LIKE ?)"
        params += [f"%{q}%"] * 3
    rows = db.execute(sql + " ORDER BY f.id DESC LIMIT 300", params).fetchall()
    spread = {r[0]: r[1] for r in db.execute("SELECT rating, COUNT(*) FROM feedback GROUP BY rating")}
    return render_template("feedback_list.html", rows=rows, stars=stars, q=q,
                           summary=feedback_summary(db), spread=spread)


# ---------------- In Memoriam (every role can see who died and why) ----------------
@app.route("/memorial")
@login_required
def memorial():
    db = get_db()
    rows = db.execute(
        "SELECT a.id, a.name, a.species, a.image, d.death_date, d.cause FROM animals a "
        "LEFT JOIN deaths d ON d.animal_id = a.id "
        "WHERE a.life_status='Deceased' OR d.id IS NOT NULL "
        "ORDER BY COALESCE(d.death_date,'') DESC, a.name").fetchall()
    return render_template("memorial.html", animals=rows)


# ---------------- Zoo timings (everyone can see, only the manager can change) ----------------
@app.route("/zoo-timings")
@login_required
def zoo_timings():
    db, today = get_db(), now_ist().date()
    return render_template(
        "zoo_timings.html",
        hours=db.execute("SELECT * FROM zoo_hours ORDER BY weekday").fetchall(),
        closures=db.execute("SELECT * FROM zoo_closures WHERE closure_date>=? ORDER BY closure_date",
                            (today.isoformat(),)).fetchall(),
        capacity=setting(db, "daily_capacity", 500), advance=setting(db, "advance_days", 30),
        week=week_strip(db, 14), weekdays=WEEKDAYS, today=today.isoformat(),
        can_edit=session.get("role") == "management",
        day=day_info(db, today))


@app.route("/zoo-timings/hours", methods=["POST"])
@login_required
@timings_editor
def save_hours():
    db, rows, errors = get_db(), [], []
    for i in range(7):
        if request.form.get(f"closed_{i}"):
            rows.append((i, None, None, 1))
            continue
        o, c = parse_time(request.form.get(f"open_{i}", "")), parse_time(request.form.get(f"close_{i}", ""))
        if not o or not c:
            errors.append(f"{WEEKDAYS[i]}: enter opening and closing times, or tick Closed.")
        elif minutes(c) <= minutes(o):
            errors.append(f"{WEEKDAYS[i]}: closing time must be after opening time.")
        else:
            rows.append((i, o.strftime("%H:%M"), c.strftime("%H:%M"), 0))
    if errors:
        for e in errors:
            flash(e, "error")
        return redirect(url_for("zoo_timings"))
    for i, o, c, closed in rows:
        if closed:
            db.execute("UPDATE zoo_hours SET is_closed=1 WHERE weekday=?", (i,))
        else:
            db.execute("UPDATE zoo_hours SET open_time=?, close_time=?, is_closed=0 WHERE weekday=?",
                       (o, c, i))
    n = cancel_closed_bookings(db)
    db.commit()
    flash("Weekly timings saved." + (f" {n} upcoming booking(s) on closed days were cancelled."
                                     if n else ""), "success")
    return redirect(url_for("zoo_timings"))


@app.route("/zoo-timings/closure", methods=["POST"])
@login_required
@timings_editor
def add_closure():
    db = get_db()
    d = parse_date(request.form.get("closure_date", ""))
    reason = " ".join(request.form.get("reason", "").split())[:100]
    if not d:
        flash("Please choose the date the zoo will be closed.", "error")
    elif d < now_ist().date():
        flash("A closure date cannot be in the past.", "error")
    elif db.execute("SELECT 1 FROM zoo_closures WHERE closure_date=?", (d.isoformat(),)).fetchone():
        flash("The zoo is already marked closed on that date.", "error")
    else:
        db.execute("INSERT INTO zoo_closures(closure_date, reason) VALUES(?,?)", (d.isoformat(), reason))
        n = cancel_closed_bookings(db)
        db.commit()
        flash(f"Zoo marked closed on {fmt_date(d.isoformat())}." +
              (f" {n} booking(s) for that day were cancelled." if n else ""), "success")
    return redirect(url_for("zoo_timings"))


@app.route("/zoo-timings/closure/delete/<int:cid>", methods=["POST"])
@login_required
@timings_editor
def delete_closure(cid):
    db = get_db()
    db.execute("DELETE FROM zoo_closures WHERE id=?", (cid,))
    db.commit()
    flash("Closure removed. The zoo follows its weekly timetable on that date again.", "success")
    return redirect(url_for("zoo_timings"))


@app.route("/zoo-timings/settings", methods=["POST"])
@login_required
@timings_editor
def save_zoo_settings():
    db = get_db()
    cap, adv = request.form.get("capacity", "").strip(), request.form.get("advance", "").strip()
    if not (cap.isdigit() and 1 <= int(cap) <= 100000):
        flash("Daily visitor limit must be a number from 1 to 100000.", "error")
    elif not (adv.isdigit() and 1 <= int(adv) <= 365):
        flash("Advance booking days must be a number from 1 to 365.", "error")
    else:
        db.execute("UPDATE zoo_settings SET value=? WHERE key='daily_capacity'", (cap,))
        db.execute("UPDATE zoo_settings SET value=? WHERE key='advance_days'", (adv,))
        db.commit()
        flash("Booking limits saved.", "success")
    return redirect(url_for("zoo_timings"))


# ======================================================================
#  Passwords, all-bookings page, daily figures and monthly reports
# ======================================================================
def office_only(f):
    """admin + management."""
    @wraps(f)
    def wrapper(*a, **kw):
        if session.get("role") not in ("admin", "management"):
            flash("You do not have access to that page.", "error")
            return redirect(url_for("dashboard"))
        return f(*a, **kw)
    return wrapper


def admin_only(f):
    @wraps(f)
    def wrapper(*a, **kw):
        if session.get("role") != "admin":
            flash("Only the admin can do that.", "error")
            return redirect(url_for("dashboard"))
        return f(*a, **kw)
    return wrapper


def safe_next(default):
    nxt = request.form.get("next", "")
    return nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for(default)


# ---------------- Change password ----------------
@app.route("/change-password", methods=["GET", "POST"])
@login_required
def change_password():
    if request.method == "POST":
        db = get_db()
        cur, new, new2 = (request.form.get(k, "") for k in ("current", "new", "confirm"))
        row = db.execute("SELECT password FROM users WHERE id=?", (session["user_id"],)).fetchone()
        errors = []
        if not row or not check_password_hash(row["password"], cur):
            errors.append("Your current password is not correct.")
        if len(new) < 6:
            errors.append("The new password must be at least 6 characters.")
        elif new != new2:
            errors.append("The two new passwords do not match.")
        elif new == cur:
            errors.append("The new password must be different from the current one.")
        if errors:
            for e in errors:
                flash(e, "error")
        else:
            db.execute("UPDATE users SET password=?, must_change=0 WHERE id=?",
                       (generate_password_hash(new), session["user_id"]))
            db.commit()
            session.pop("must_change", None)
            flash("Your password was changed.", "success")
            return redirect(url_for("dashboard"))
    return render_template("change_password.html", forced=bool(session.get("must_change")))


# ---------------- Daily figures ----------------
def salary_per_day(db, ds):
    """One day's share of that month's salaries (payroll if made, otherwise the salary structure)."""
    month = ds[:7]
    first = datetime.strptime(month + "-01", "%Y-%m-%d").date()
    days = calendar.monthrange(first.year, first.month)[1]
    row = db.execute("SELECT COUNT(*) n, COALESCE(SUM(net),0) t FROM payroll WHERE month=?",
                     (month,)).fetchone()
    total = row["t"] if row["n"] else (db.execute(
        "SELECT COALESCE(SUM(base_salary + COALESCE(allowance,0)),0) FROM staff_pay").fetchone()[0])
    return round(total / days, 2)


def day_stats(db, ds):
    """Bookings, tickets, revenue, expenses and profit for one date (YYYY-MM-DD)."""
    t = db.execute("SELECT COUNT(*) n, COALESCE(SUM(price),0) rev, "
                   "COALESCE(SUM(CASE WHEN booking_id IS NOT NULL THEN 1 ELSE 0 END),0) online "
                   "FROM tickets WHERE issue_date=?", (ds,)).fetchone()
    b = db.execute("SELECT COALESCE(SUM(status='Booked'),0) ok, "
                   "COALESCE(SUM(status LIKE 'Cancelled%'),0) can FROM bookings WHERE visit_date=?",
                   (ds,)).fetchone()
    other = db.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE expense_date=? "
                       "AND category!='Salaries'", (ds,)).fetchone()[0]
    sal = salary_per_day(db, ds)        # salaries are shared over the days, not charged on payday
    exp = other + sal
    made = db.execute("SELECT COUNT(*) FROM bookings WHERE substr(booked_at,1,10)=?", (ds,)).fetchone()[0]
    types = db.execute("SELECT ticket_type, COUNT(*) n, COALESCE(SUM(price),0) rev FROM tickets "
                       "WHERE issue_date=? GROUP BY ticket_type ORDER BY rev DESC", (ds,)).fetchall()
    mix = {r["m"]: r["rev"] for r in db.execute(
        f"SELECT {PAY_SQL} m, COALESCE(SUM(price),0) rev FROM tickets WHERE issue_date=? GROUP BY m", (ds,))}
    return {"rev_online": mix.get("Online", 0), "rev_cash": mix.get("Cash", 0),
            "rev_upi": mix.get("UPI", 0), "offline": t["n"] - t["online"], "date": ds, "label": fmt_date(ds), "bookings": b["ok"], "cancelled": b["can"],
            "new_bookings": made, "tickets": t["n"], "online": t["online"],
            "walkin": t["n"] - t["online"], "revenue": t["rev"], "expenses": exp,
            "salary_share": sal, "other_expenses": other,
            "profit": t["rev"] - exp, "types": [dict(x) for x in types]}


def parse_month(v):
    try:
        return datetime.strptime(str(v), "%Y-%m").date()
    except ValueError:
        return None


def month_report(db, first):
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    a, b = first.isoformat(), last.isoformat()
    tick = {r["issue_date"]: r for r in db.execute(
        "SELECT issue_date, COUNT(*) n, COALESCE(SUM(price),0) rev, "
        "COALESCE(SUM(CASE WHEN booking_id IS NOT NULL THEN 1 ELSE 0 END),0) online "
        "FROM tickets WHERE issue_date BETWEEN ? AND ? GROUP BY issue_date", (a, b))}
    book = {r["visit_date"]: r for r in db.execute(
        "SELECT visit_date, COALESCE(SUM(status='Booked'),0) ok, "
        "COALESCE(SUM(status LIKE 'Cancelled%'),0) can FROM bookings "
        "WHERE visit_date BETWEEN ? AND ? GROUP BY visit_date", (a, b))}
    exp = {r[0]: r[1] for r in db.execute(
        "SELECT expense_date, SUM(amount) FROM expenses WHERE expense_date BETWEEN ? AND ? "
        "AND category!='Salaries' GROUP BY expense_date", (a, b))}
    sal_day = salary_per_day(db, a)         # salaries are shared equally over the days (up to today)
    days, today = [], now_ist().date()
    upcoming = {"bookings": 0, "tickets": 0, "revenue": 0}
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        ds = d.isoformat()
        t, k = tick.get(ds), book.get(ds)
        n, online = (t["n"], t["online"]) if t else (0, 0)
        sal = sal_day if d <= today else 0
        rev, ex = (t["rev"] if t else 0), exp.get(ds, 0) + sal
        bk, can = (k["ok"], k["can"]) if k else (0, 0)
        if d > today:             # not visited yet: keep out of revenue and profit
            upcoming["bookings"] += bk
            upcoming["tickets"] += n
            upcoming["revenue"] += rev
            n = online = bk = can = rev = 0
        days.append({"date": ds, "label": d.strftime("%d %b"), "weekday": d.strftime("%a"),
                     "bookings": bk, "cancelled": can,
                     "online": online, "walkin": n - online, "tickets": n,
                     "revenue": rev, "expenses": ex, "profit": rev - ex})
    tot = {k: sum(d[k] for d in days) for k in
           ("bookings", "cancelled", "online", "walkin", "tickets", "revenue", "expenses", "profit")}
    upto = min(last, today).isoformat()
    mixm = {r["m"]: r["rev"] for r in db.execute(
        f"SELECT {PAY_SQL} m, COALESCE(SUM(price),0) rev FROM tickets "
        "WHERE issue_date BETWEEN ? AND ? GROUP BY m", (a, upto))}
    tot.update(rev_online=mixm.get("Online", 0), rev_cash=mixm.get("Cash", 0), rev_upi=mixm.get("UPI", 0))
    best = max(days, key=lambda d: d["revenue"]) if tot["revenue"] else None
    busy = max(days, key=lambda d: d["tickets"]) if tot["tickets"] else None
    types = [dict(r) for r in db.execute(
        "SELECT ticket_type, COUNT(*) n, COALESCE(SUM(price),0) rev FROM tickets "
        "WHERE issue_date BETWEEN ? AND ? GROUP BY ticket_type ORDER BY rev DESC", (a, b))]
    cats = [dict(r) for r in db.execute(
        "SELECT category, SUM(amount) amt FROM expenses WHERE expense_date BETWEEN ? AND ? "
        "AND category!='Salaries' GROUP BY category", (a, b))]
    rows = [dict(r) for r in db.execute(
        "SELECT expense_date, category, description, amount FROM expenses "
        "WHERE expense_date BETWEEN ? AND ? AND category!='Salaries' ORDER BY expense_date, id", (a, b))]
    sal_days = sum(1 for d in days if d["date"] <= today.isoformat())
    sal_total = round(sal_day * sal_days, 2)
    if sal_total:
        cats.append({"category": "Salaries", "amt": sal_total})
        rows.append({"expense_date": min(last, today).isoformat(), "category": "Salaries",
                     "description": f"Staff salaries, shared over {sal_days} day(s) of the month",
                     "amount": sal_total})
    cats.sort(key=lambda c: -c["amt"])
    return {"month": first.strftime("%Y-%m"), "title": first.strftime("%B %Y"), "days": days,
            "totals": tot, "best": best, "busiest": busy, "types": types, "cats": cats,
            "expense_rows": rows, "upcoming": upcoming,
            "has_sample": bool(db.execute(
                "SELECT (SELECT COUNT(*) FROM tickets WHERE sample=1 AND issue_date BETWEEN ? AND ?) + "
                "(SELECT COUNT(*) FROM expenses WHERE sample=1 AND expense_date BETWEEN ? AND ?)",
                (a, b, a, b)).fetchone()[0]),
            "open_days": sum(1 for d in days if d["tickets"]),
            "generated": now_ist().strftime("%d %b %Y, %I:%M %p IST")}


def report_note(rep):
    note = ("Revenue is counted on the visit date and assumes everyone who booked came. "
            "Cancelled bookings are not counted as revenue. Staff salaries are shared equally over "
            "the days of the month.")
    u = rep["upcoming"]
    if u["tickets"]:
        note += (f" Pre-booked for later dates this month (not counted above): "
                 f"{u['tickets']} ticket(s) worth Rs. {u['revenue']:,.2f}.")
    return note


def build_xlsx(rep):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    money, bold = '"₹"#,##0.00', Font(bold=True)
    head_fill = PatternFill("solid", fgColor="2D6A4F")
    thin = Side(style="thin", color="BBBBBB")

    def header(ws, row, labels):
        for i, text in enumerate(labels, 1):
            c = ws.cell(row=row, column=i, value=text)
            c.font, c.fill = Font(bold=True, color="FFFFFF"), head_fill
            c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    n = len(rep["days"])
    tr = n + 2                                   # totals row on the Daily sheet
    ws["A1"] = f"Digital Zoo - Monthly Report: {rep['title']}"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Generated {rep['generated']}"
    rows = [("Total ticket revenue", f"=Daily!H{tr}", money),
            ("Total expenses", f"=Daily!I{tr}", money),
            ("Profit (revenue - expenses)", f"=Daily!J{tr}", money),
            ("Total tickets", f"=Daily!G{tr}", "0"),
            ("Online bookings", f"=Daily!C{tr}", "0"),
            ("Cancelled bookings", f"=Daily!D{tr}", "0"),
            ("Days with ticket sales", rep["open_days"], "0"),
            ("Average revenue per selling day", f"=IF(B10=0,0,B4/B10)", money),
            ("Highest revenue day", f"{rep['best']['label']} ({rep['best']['revenue']:g})" if rep["best"] else "-", "@"),
            ("Busiest day (tickets)", f"{rep['busiest']['label']} ({rep['busiest']['tickets']})" if rep["busiest"] else "-", "@")]
    for i, (label, val, fmt) in enumerate(rows, 4):
        ws.cell(row=i, column=1, value=label).font = bold
        c = ws.cell(row=i, column=2, value=val)
        c.number_format = fmt
        c.alignment = Alignment(horizontal="right")
    ws["A15"] = report_note(rep)
    ws["A15"].font = Font(italic=True, color="666666")
    for i, (label, key) in enumerate((("Revenue received online (UPI QR)", "rev_online"),
                                      ("Revenue received offline - cash", "rev_cash"),
                                      ("Revenue received offline - UPI", "rev_upi")), 17):
        ws.cell(row=i, column=1, value=label).font = bold
        ws.cell(row=i, column=2, value=rep["totals"][key]).number_format = money
    ws.column_dimensions["A"].width = 38
    ws.column_dimensions["B"].width = 26

    dl = wb.create_sheet("Daily")
    header(dl, 1, ["Date", "Day", "Bookings", "Cancelled", "Online tickets", "Offline tickets",
                   "Total tickets", "Revenue (₹)", "Expenses (₹)", "Profit (₹)"])
    for i, d in enumerate(rep["days"], 2):
        dl.cell(row=i, column=1, value=datetime.strptime(d["date"], "%Y-%m-%d").date()).number_format = "dd-mmm-yyyy"
        dl.cell(row=i, column=2, value=d["weekday"])
        dl.cell(row=i, column=3, value=d["bookings"])
        dl.cell(row=i, column=4, value=d["cancelled"])
        dl.cell(row=i, column=5, value=d["online"])
        dl.cell(row=i, column=6, value=d["walkin"])
        dl.cell(row=i, column=7, value=f"=E{i}+F{i}")
        dl.cell(row=i, column=8, value=d["revenue"]).number_format = money
        dl.cell(row=i, column=9, value=d["expenses"]).number_format = money
        dl.cell(row=i, column=10, value=f"=H{i}-I{i}").number_format = money
    dl.cell(row=tr, column=1, value="TOTAL").font = bold
    for col in range(3, 11):
        L = "ABCDEFGHIJ"[col - 1]
        c = dl.cell(row=tr, column=col, value=f"=SUM({L}2:{L}{n + 1})")
        c.font = bold
        c.border = Border(top=thin)
        if col >= 8:
            c.number_format = money
    for L, w in zip("ABCDEFGHIJ", (14, 7, 10, 10, 12, 12, 12, 16, 16, 16)):
        dl.column_dimensions[L].width = w
    dl.freeze_panes = "A2"

    ty = wb.create_sheet("By ticket type")
    header(ty, 1, ["Ticket type", "Tickets sold", "Revenue (₹)"])
    for i, t in enumerate(rep["types"], 2):
        ty.cell(row=i, column=1, value=t["ticket_type"])
        ty.cell(row=i, column=2, value=t["n"])
        ty.cell(row=i, column=3, value=t["rev"]).number_format = money
    e = len(rep["types"]) + 2
    ty.cell(row=e, column=1, value="TOTAL").font = bold
    ty.cell(row=e, column=2, value=f"=SUM(B2:B{e - 1})").font = bold
    c = ty.cell(row=e, column=3, value=f"=SUM(C2:C{e - 1})")
    c.font, c.number_format = bold, money
    for L, w in zip("ABC", (18, 14, 16)):
        ty.column_dimensions[L].width = w

    ex = wb.create_sheet("Expenses")
    header(ex, 1, ["Date", "Category", "Description", "Amount (₹)"])
    for i, r in enumerate(rep["expense_rows"], 2):
        ex.cell(row=i, column=1, value=datetime.strptime(r["expense_date"], "%Y-%m-%d").date()).number_format = "dd-mmm-yyyy"
        ex.cell(row=i, column=2, value=r["category"])
        ex.cell(row=i, column=3, value=r["description"])
        ex.cell(row=i, column=4, value=r["amount"]).number_format = money
    e = len(rep["expense_rows"]) + 2
    ex.cell(row=e, column=1, value="TOTAL").font = bold
    c = ex.cell(row=e, column=4, value=f"=SUM(D2:D{e - 1})")
    c.font, c.number_format = bold, money
    ex.cell(row=e + 2, column=1, value="By category").font = bold
    for i, cat in enumerate(rep["cats"], e + 3):
        ex.cell(row=i, column=1, value=cat["category"])
        ex.cell(row=i, column=4, value=cat["amt"]).number_format = money
    for L, w in zip("ABCD", (14, 16, 44, 16)):
        ex.column_dimensions[L].width = w

    # ---- charts sheet ----
    from openpyxl.chart import BarChart, PieChart, Reference
    ch = wb.create_sheet("Charts")
    ch["A1"] = "Charts for " + rep["title"]
    ch["A1"].font = Font(bold=True, size=14)
    bar = BarChart()
    bar.type, bar.title, bar.height, bar.width = "col", "Daily revenue and expenses (₹)", 9, 26
    bar.add_data(Reference(dl, min_col=8, max_col=9, min_row=1, max_row=n + 1), titles_from_data=True)
    bar.set_categories(Reference(dl, min_col=1, min_row=2, max_row=n + 1))
    ch.add_chart(bar, "A3")
    header(ch, 22, ["Expense category", "Amount (₹)"])
    for i, cat in enumerate(rep["cats"], 23):
        ch.cell(row=i, column=1, value=cat["category"])
        ch.cell(row=i, column=2, value=cat["amt"]).number_format = money
    if rep["cats"]:
        pie = PieChart()
        pie.title, pie.height, pie.width = "Expenses by category", 9, 13
        pie.add_data(Reference(ch, min_col=2, min_row=22, max_row=22 + len(rep["cats"])), titles_from_data=True)
        pie.set_categories(Reference(ch, min_col=1, min_row=23, max_row=22 + len(rep["cats"])))
        ch.add_chart(pie, "D22")
    mrow = 23 + max(len(rep["cats"]), 8) + 2
    header(ch, mrow, ["Revenue received", "Amount (₹)"])
    for i, (label, key) in enumerate((("Online (UPI QR)", "rev_online"), ("Offline - cash", "rev_cash"),
                                      ("Offline - UPI", "rev_upi")), mrow + 1):
        ch.cell(row=i, column=1, value=label)
        ch.cell(row=i, column=2, value=rep["totals"][key]).number_format = money
    mix = BarChart()
    mix.type, mix.title, mix.height, mix.width, mix.legend = "bar", "Revenue by payment type (₹)", 7, 13, None
    mix.add_data(Reference(ch, min_col=2, min_row=mrow, max_row=mrow + 3), titles_from_data=True)
    mix.set_categories(Reference(ch, min_col=1, min_row=mrow + 1, max_row=mrow + 3))
    ch.add_chart(mix, f"D{mrow}")
    ch.column_dimensions["A"].width, ch.column_dimensions["B"].width = 26, 16

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def build_pdf(rep):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    inr = lambda x: f"Rs. {x:,.2f}"           # the built-in PDF fonts have no rupee sign
    green = colors.HexColor("#2d6a4f")
    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=14 * mm, rightMargin=14 * mm,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            title=f"Zoo monthly report {rep['title']}")

    def table(data, widths, right_from=1, total=False):
        t = Table(data, colWidths=widths, repeatRows=1)
        st = [("BACKGROUND", (0, 0), (-1, 0), green), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
              ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 8.5),
              ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#bbbbbb")),
              ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f1f5f0")]),
              ("ALIGN", (right_from, 0), (-1, -1), "RIGHT"), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")]
        if total:
            st += [("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
                   ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#d8f3dc"))]
        t.setStyle(TableStyle(st))
        return t

    T = rep["totals"]
    out = [Paragraph(f"Digital Zoo - Monthly Report: {rep['title']}", styles["Title"]),
           Paragraph(f"Generated {rep['generated']}", styles["Normal"]), Spacer(1, 6 * mm)]
    summary = [["Measure", "Value"],
               ["Total ticket revenue", inr(T["revenue"])], ["Total expenses", inr(T["expenses"])],
               ["Profit (revenue - expenses)", inr(T["profit"])], ["Total tickets", str(T["tickets"])],
               ["Online bookings", str(T["bookings"])], ["Cancelled bookings", str(T["cancelled"])],
               ["Revenue received online (UPI QR)", inr(T["rev_online"])],
               ["Revenue received offline - cash", inr(T["rev_cash"])],
               ["Revenue received offline - UPI", inr(T["rev_upi"])],
               ["Highest revenue day", f"{rep['best']['label']} ({inr(rep['best']['revenue'])})" if rep["best"] else "-"],
               ["Busiest day (tickets)", f"{rep['busiest']['label']} ({rep['busiest']['tickets']})" if rep["busiest"] else "-"]]
    out += [table(summary, [70 * mm, 70 * mm]), Spacer(1, 6 * mm)]

    # ---- graphs ----
    from reportlab.graphics.charts.barcharts import VerticalBarChart
    from reportlab.graphics.charts.piecharts import Pie
    from reportlab.graphics.shapes import Drawing, String
    days = rep["days"]
    dr = Drawing(260 * mm, 62 * mm)
    bc = VerticalBarChart()
    bc.x, bc.y, bc.width, bc.height = 18 * mm, 10 * mm, 235 * mm, 46 * mm
    bc.data = [[d["revenue"] for d in days], [d["expenses"] for d in days]]
    bc.categoryAxis.categoryNames = [d["label"][:2] for d in days]
    bc.categoryAxis.labels.fontSize = 6
    bc.valueAxis.labels.fontSize = 7
    bc.valueAxis.valueMin = 0
    bc.bars[0].fillColor, bc.bars[1].fillColor = green, colors.HexColor("#d1495b")
    bc.barSpacing, bc.groupSpacing = 0.3, 1.5
    dr.add(bc)
    dr.add(String(18 * mm, 58 * mm, "Daily revenue (green) and expenses (red), Rs.", fontSize=9))
    out += [Paragraph("Graphs", styles["Heading2"]), dr]
    pie_items = [(c["category"], c["amt"]) for c in rep["cats"] if c["amt"] > 0]
    if pie_items:
        pd = Drawing(260 * mm, 70 * mm)
        pie = Pie()
        pie.x, pie.y, pie.width, pie.height = 10 * mm, 5 * mm, 56 * mm, 56 * mm
        pie.data = [v for _, v in pie_items]
        pie.labels = None
        palette = ["#2d6a4f", "#d1495b", "#3a86a8", "#e9a23b", "#7b5ea7", "#52b788", "#8d99ae", "#ef476f",
                   "#118ab2", "#ffd166", "#6d6875", "#06d6a0"]
        for i in range(len(pie_items)):
            pie.slices[i].fillColor = colors.HexColor(palette[i % len(palette)])
        pd.add(pie)
        total_e = sum(v for _, v in pie_items) or 1
        for i, (label, v) in enumerate(pie_items[:12]):
            y = 62 * mm - i * 5 * mm
            from reportlab.graphics.shapes import Rect
            pd.add(Rect(80 * mm, y - 1 * mm, 3 * mm, 3 * mm, fillColor=colors.HexColor(palette[i % len(palette)]),
                        strokeColor=None))
            pd.add(String(86 * mm, y, f"{label}: {inr(v)} ({v * 100 / total_e:.0f}%)", fontSize=8))
        pd.add(String(10 * mm, 64 * mm, "Expenses by category", fontSize=9))
        out += [pd]
    out += [Spacer(1, 4 * mm)]

    daily = [["Date", "Day", "Bookings", "Cancelled", "Online", "Offline", "Tickets",
              "Revenue", "Expenses", "Profit"]]
    for d in rep["days"]:
        daily.append([d["label"], d["weekday"], d["bookings"], d["cancelled"], d["online"], d["walkin"],
                      d["tickets"], inr(d["revenue"]), inr(d["expenses"]), inr(d["profit"])])
    daily.append(["TOTAL", "", T["bookings"], T["cancelled"], T["online"], T["walkin"], T["tickets"],
                  inr(T["revenue"]), inr(T["expenses"]), inr(T["profit"])])
    out += [Paragraph("Daily figures", styles["Heading2"]),
            table(daily, [20 * mm, 14 * mm, 20 * mm, 20 * mm, 18 * mm, 18 * mm, 18 * mm,
                          34 * mm, 34 * mm, 34 * mm], right_from=2, total=True), Spacer(1, 6 * mm)]

    types = [["Ticket type", "Tickets sold", "Revenue"]] + \
            [[t["ticket_type"], t["n"], inr(t["rev"])] for t in rep["types"]] + \
            [["TOTAL", T["tickets"], inr(T["revenue"])]]
    out += [Paragraph("Revenue by ticket type", styles["Heading2"]),
            table(types, [50 * mm, 35 * mm, 45 * mm], total=True), Spacer(1, 6 * mm)]
    cats = [["Expense category", "Amount"]] + [[c["category"], inr(c["amt"])] for c in rep["cats"]] + \
           [["TOTAL", inr(T["expenses"])]]
    out += [Paragraph("Expenses by category", styles["Heading2"]),
            table(cats, [60 * mm, 45 * mm], total=True), Spacer(1, 4 * mm),
            Paragraph(report_note(rep), styles["Italic"])]
    doc.build(out)
    buf.seek(0)
    return buf


def _nice_max(v):
    if v <= 0:
        return 1
    mag = 10 ** (len(str(int(v))) - 1)
    for k in (1, 2, 2.5, 5, 10):
        if v <= k * mag:
            return k * mag
    return 10 * mag


def chart_daily_svg(days):
    """Grouped bars: revenue (green) and expenses (red) for every day of the month."""
    from markupsafe import Markup, escape
    W, H, L, B, T = 920, 300, 62, 34, 16
    top = _nice_max(max([d["revenue"] for d in days] + [d["expenses"] for d in days] + [1]))
    pw, ph = W - L - 10, H - B - T
    step = pw / max(len(days), 1)
    bw = max(2.0, step * 0.36)
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Daily revenue and expenses">']
    for i in range(5):
        y = T + ph - ph * i / 4
        out.append(f'<line x1="{L}" x2="{W - 10}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e1e8e1"/>'
                   f'<text x="{L - 6}" y="{y + 4:.1f}" text-anchor="end" font-size="11" fill="#667">'
                   f'₹{top * i / 4 / 1000:g}k</text>')
    for i, d in enumerate(days):
        x = L + i * step + step / 2
        for k, (key, col) in enumerate((("revenue", "#2d6a4f"), ("expenses", "#d1495b"))):
            h = ph * d[key] / top
            out.append(f'<rect x="{x - bw + k * bw:.1f}" y="{T + ph - h:.1f}" width="{bw:.1f}" '
                       f'height="{h:.1f}" fill="{col}"><title>{escape(d["label"])}: {key} '
                       f'₹{d[key]:,.0f}</title></rect>')
        if i % 3 == 0 or len(days) <= 10:
            out.append(f'<text x="{x:.1f}" y="{H - 14}" text-anchor="middle" font-size="10" '
                       f'fill="#667">{d["label"][:2]}</text>')
    out.append(f'<text x="{L}" y="{H - 1}" font-size="10" fill="#667">day of month</text></svg>')
    return Markup("".join(out))


def chart_bars_svg(items, color="#2d6a4f"):
    """Horizontal bars for [(label, value)]."""
    from markupsafe import Markup, escape
    items = [(l, v) for l, v in items if v]
    if not items:
        return Markup("")
    W, row, L = 560, 30, 170
    top = max(v for _, v in items)
    H = row * len(items) + 8
    out = [f'<svg viewBox="0 0 {W} {H}" width="100%" role="img">']
    for i, (label, v) in enumerate(items):
        y, w = 4 + i * row, (W - L - 90) * v / top
        out.append(f'<text x="{L - 8}" y="{y + 18}" text-anchor="end" font-size="12" fill="#334">'
                   f'{escape(label)}</text><rect x="{L}" y="{y + 4}" width="{max(w, 2):.1f}" height="18" '
                   f'rx="3" fill="{color}"/><text x="{L + w + 6:.1f}" y="{y + 18}" font-size="12" '
                   f'fill="#334">₹{v:,.0f}</text>')
    out.append("</svg>")
    return Markup("".join(out))


@app.route("/reports")
@login_required
@office_only
def reports():
    db, today = get_db(), now_ist().date()
    d = parse_date(request.args.get("date", "")) or today
    first = parse_month(request.args.get("month", "")) or today.replace(day=1)
    rep = month_report(db, first)
    T = rep["totals"]
    charts = {"daily": chart_daily_svg([x for x in rep["days"] if x["date"] <= today.isoformat()]),
              "cats": chart_bars_svg([(c["category"], c["amt"]) for c in rep["cats"]], "#d1495b"),
              "mix": chart_bars_svg([("Online (UPI QR)", T["rev_online"]), ("Offline - Cash", T["rev_cash"]),
                                     ("Offline - UPI", T["rev_upi"])]),
              "types": chart_bars_svg([(t["ticket_type"], t["rev"]) for t in rep["types"]], "#3a86a8")}
    return render_template("reports.html", day=day_stats(db, d.isoformat()), rep=rep, charts=charts,
                           date=d.isoformat(), month=first.strftime("%Y-%m"), today=today.isoformat())


def _report_for_request():
    first = parse_month(request.args.get("month", "")) or now_ist().date().replace(day=1)
    return month_report(get_db(), first)


@app.route("/reports/monthly.xlsx")
@login_required
@office_only
def report_excel():
    rep = _report_for_request()
    try:
        buf = build_xlsx(rep)
    except ImportError:
        flash("Excel export needs the openpyxl package. Run: pip install openpyxl", "error")
        return redirect(url_for("reports", month=rep["month"]))
    return send_file(buf, as_attachment=True, download_name=f"zoo-report-{rep['month']}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.route("/reports/monthly.pdf")
@login_required
@office_only
def report_pdf():
    rep = _report_for_request()
    try:
        buf = build_pdf(rep)
    except ImportError:
        flash("PDF export needs the reportlab package. Run: pip install reportlab", "error")
        return redirect(url_for("reports", month=rep["month"]))
    return send_file(buf, as_attachment=True, download_name=f"zoo-report-{rep['month']}.pdf",
                     mimetype="application/pdf")


# ---------------- All bookings (admin + management see, admin cancels) ----------------
@app.route("/admin/bookings")
@login_required
@office_only
def admin_bookings():
    db, today = get_db(), now_ist().date()
    d = parse_date(request.args.get("date", ""))
    status = request.args.get("status", "")
    q = request.args.get("q", "").strip()
    sql = ("SELECT b.*, u.username, u.full_name, u.phone FROM bookings b "
           "LEFT JOIN users u ON u.id = b.user_id WHERE 1=1")
    params = []
    if d:
        sql += " AND b.visit_date=?"
        params.append(d.isoformat())
    if status == "Booked":
        sql += " AND b.status='Booked'"
    elif status == "Cancelled":
        sql += " AND b.status LIKE 'Cancelled%'"
    if q:
        sql += " AND (b.code LIKE ? OR u.username LIKE ? OR u.full_name LIKE ? OR u.phone LIKE ?)"
        params += [f"%{q}%"] * 4
    rows = []
    for r in db.execute(sql + " ORDER BY b.visit_date DESC, b.id DESC LIMIT 300", params).fetchall():
        v = booking_view(r, today)
        v.update(name=r["full_name"] or r["username"] or "—", username=r["username"] or "—",
                 phone=r["phone"] or "—",
                 admin_cancel=r["status"] == "Booked" and r["visit_date"] >= today.isoformat())
        rows.append(v)
    return render_template("admin_bookings.html", rows=rows, date=d.isoformat() if d else "",
                           status=status, q=q, back=request.full_path.rstrip("?"),
                           stats=day_stats(db, (d or today).isoformat()),
                           is_admin=session.get("role") == "admin")


@app.route("/admin/bookings/cancel/<int:bid>", methods=["POST"])
@login_required
@admin_only
def admin_cancel_booking(bid):
    db = get_db()
    b = db.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
    if not b:
        abort(404)
    if b["status"] != "Booked" or b["visit_date"] < now_ist().date().isoformat():
        flash("This booking can no longer be cancelled.", "error")
    else:
        cancel_booking(db, b, "Cancelled by admin")
        db.commit()
        flash(f"Booking {b['code']} was cancelled.", "success")
    return redirect(safe_next("admin_bookings"))

def collect_at_entrance(db, b, how):
    """Records money collected at the entrance counter. Returns (ok, message)."""
    today = now_ist().date()
    if how not in ("Cash", "UPI"):
        how = "Cash"
    if b["status"] != "Booked" or (b["pay_status"] or "Pending") != "Pending":
        return False, "This booking has nothing left to collect."
    if b["visit_date"] > today.isoformat():
        return False, "Payment at the entrance can be recorded on the visit day."
    now = now_ist()
    db.execute("UPDATE bookings SET pay_method='Offline', pay_status='Paid', pay_via=?, "
               "pay_ref=?, paid_at=? WHERE id=?",
               (f"{how} at entrance", "CTR" + now.strftime("%y%m%d%H%M%S"),
                now.strftime("%Y-%m-%d %H:%M"), b["id"]))
    db.execute("UPDATE tickets SET pay_mode=? WHERE booking_id=?", (how, b["id"]))
    db.commit()
    return True, f"Booking {b['code']}: ₹{b['total']:g} recorded as paid ({how.lower()})."


@app.route("/admin/bookings/<int:bid>/paid", methods=["POST"])
@login_required
@admin_only
def admin_mark_paid(bid):
    """Money collected at the entrance counter."""
    db = get_db()
    b = db.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
    if not b:
        abort(404)
    ok, msg = collect_at_entrance(db, b, request.form.get("how", "Cash"))
    flash(msg, "success" if ok else "error")
    return redirect(safe_next("admin_bookings"))


# ---------------- Finishing tasks from the daily task list ----------------
def my_staff_row(db, role):
    """The logged-in staff member's profile if they have the given staff role, else None."""
    if session.get("role") != "staff" or not session.get("staff_id"):
        return None
    s = db.execute("SELECT * FROM staff WHERE id=?", (session["staff_id"],)).fetchone()
    return s if s and s["role"] == role else None


@app.route("/tasks/checkup/<int:aid>", methods=["POST"])
@login_required
def task_checkup(aid):
    """A veterinarian records a check-up of an animal they look after."""
    db, back = get_db(), redirect(url_for("my_tasks"))
    vet = my_staff_row(db, "Veterinarian")
    if not vet:
        flash("Only the veterinarian can record a check-up.", "error")
        return back
    a = db.execute("SELECT * FROM animals WHERE id=?", (aid,)).fetchone()
    if not a or (a["life_status"] or "Alive") == "Deceased":
        abort(404)
    last = db.execute("SELECT vet_name FROM health WHERE animal_id=? AND vet_name IS NOT NULL "
                      "AND TRIM(vet_name) NOT IN ('', '—') ORDER BY checkup_date DESC, id DESC LIMIT 1",
                      (aid,)).fetchone()
    if not last or last["vet_name"].strip().lower() != vet["name"].strip().lower():
        flash("This animal is not assigned to you.", "error")
        return back
    status = request.form.get("status", "")
    diag = " ".join(request.form.get("diagnosis", "").split())
    treat = " ".join(request.form.get("treatment", "").split())
    if status not in ("Healthy", "Under Treatment", "Critical"):
        flash("Choose the animal's health status.", "error")
    elif not 3 <= len(diag) <= 100 or not 3 <= len(treat) <= 100:
        flash("Write the diagnosis and the treatment (3 to 100 characters each).", "error")
    else:
        db.execute("INSERT INTO health(animal_id,vet_name,diagnosis,treatment,checkup_date) "
                   "VALUES(?,?,?,?,?)",
                   (aid, vet["name"], diag, treat, now_ist().strftime("%Y-%m-%d")))
        db.execute("UPDATE animals SET health_status=? WHERE id=?", (status, aid))
        db.commit()
        flash(f"Check-up of {a['name']} saved. Health status: {status}.", "success")
    return back


@app.route("/tasks/maintenance/<int:mid>/<action>", methods=["POST"])
@login_required
def task_maintenance(mid, action):
    """Maintenance staff start a job and mark it completed."""
    db, back = get_db(), redirect(url_for("my_tasks"))
    if not my_staff_row(db, "Maintenance"):
        flash("Only maintenance staff can update maintenance jobs.", "error")
        return back
    m = db.execute("SELECT * FROM maintenance WHERE id=?", (mid,)).fetchone()
    if not m:
        abort(404)
    if action == "start" and m["status"] == "Pending":
        db.execute("UPDATE maintenance SET status='In Progress' WHERE id=?", (mid,))
        flash("Job started.", "success")
    elif action == "done" and m["status"] != "Completed":
        db.execute("UPDATE maintenance SET status='Completed' WHERE id=?", (mid,))
        flash("Job marked as completed. Well done!", "success")
    else:
        flash("Nothing to change for this job.", "error")
    db.commit()
    return back


@app.route("/tasks/collect/<int:bid>", methods=["POST"])
@login_required
def task_collect(bid):
    """Ticket counter staff record payment taken at the entrance."""
    db, back = get_db(), redirect(url_for("my_tasks"))
    if not my_staff_row(db, "Ticket Counter"):
        flash("Only ticket counter staff can record entrance payments.", "error")
        return back
    b = db.execute("SELECT * FROM bookings WHERE id=?", (bid,)).fetchone()
    if not b:
        abort(404)
    ok, msg = collect_at_entrance(db, b, request.form.get("how", "Cash"))
    flash(msg, "success" if ok else "error")
    return back


# ---------------- Staff complaints ----------------
@app.route("/complaints")
@login_required
@staff_up
def complaints():
    """Staff raise complaints and follow their status; admin handles them; management can read."""
    db, role = get_db(), session.get("role")
    status = request.args.get("status", "")
    cat = request.args.get("category", "")
    sql, params = "SELECT * FROM complaints WHERE 1=1", []
    if role == "staff":
        sql += " AND user_id=?"
        params.append(session["user_id"])
    if status in COMPLAINT_STATUSES:
        sql += " AND status=?"
        params.append(status)
    if cat in COMPLAINT_CATEGORIES:
        sql += " AND category=?"
        params.append(cat)
    rows = db.execute(sql + " ORDER BY CASE status WHEN 'Open' THEN 0 WHEN 'In Progress' THEN 1 "
                      "ELSE 2 END, CASE priority WHEN 'High' THEN 0 WHEN 'Medium' THEN 1 ELSE 2 END, "
                      "id DESC LIMIT 300", params).fetchall()
    base, bparams = "SELECT COUNT(*) FROM complaints WHERE status=?", []
    if role == "staff":
        base += " AND user_id=?"
        bparams = [session["user_id"]]
    counts = {s: db.execute(base, [s] + bparams).fetchone()[0] for s in COMPLAINT_STATUSES}
    return render_template("complaints.html", rows=rows, status=status, category=cat,
                           categories=COMPLAINT_CATEGORIES, statuses=COMPLAINT_STATUSES,
                           counts=counts, is_staff=role == "staff", is_admin=role == "admin",
                           form=request.form)


@app.route("/complaints/new", methods=["POST"])
@login_required
def complaint_new():
    if session.get("role") != "staff":
        flash("Only staff can raise complaints.", "error")
        return redirect(url_for("complaints"))
    f = request.form
    cat, pri = f.get("category", ""), f.get("priority", "")
    subject = " ".join(f.get("subject", "").split())
    details = f.get("details", "").strip()
    errors = []
    if cat not in COMPLAINT_CATEGORIES:
        errors.append("Please choose what the complaint is about.")
    if pri not in ("Low", "Medium", "High"):
        errors.append("Please choose a priority.")
    if not 3 <= len(subject) <= 80:
        errors.append("Give the complaint a short title (3 to 80 characters).")
    if not 10 <= len(details) <= 1000:
        errors.append("Describe the problem in 10 to 1000 characters.")
    if errors:
        for e in errors:
            flash(e, "error")
        return complaints()
    db = get_db()
    who = db.execute("SELECT name FROM staff WHERE id=?", (session.get("staff_id"),)).fetchone()
    now = now_ist().strftime("%Y-%m-%d %H:%M")
    db.execute("INSERT INTO complaints(user_id,by_name,category,subject,details,priority,status,"
               "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
               (session["user_id"], who["name"] if who else session["user"], cat, subject, details,
                pri, "Open", now, now))
    db.commit()
    flash("Your complaint was sent to the admin.", "success")
    return redirect(url_for("complaints"))


@app.route("/complaints/<int:cid>/update", methods=["POST"])
@login_required
@admin_only
def complaint_update(cid):
    db = get_db()
    c = db.execute("SELECT * FROM complaints WHERE id=?", (cid,)).fetchone()
    if not c:
        abort(404)
    status = request.form.get("status", "")
    reply = " ".join(request.form.get("reply", "").split())[:500]
    if status not in COMPLAINT_STATUSES:
        flash("Choose a valid status.", "error")
    else:
        db.execute("UPDATE complaints SET status=?, reply=?, replied_by=?, updated_at=? WHERE id=?",
                   (status, reply or None, session["user"], now_ist().strftime("%Y-%m-%d %H:%M"), cid))
        db.commit()
        flash(f"Complaint #{cid} marked {status}.", "success")
    return redirect(safe_next("complaints"))


@app.route("/complaints/<int:cid>/withdraw", methods=["POST"])
@login_required
def complaint_withdraw(cid):
    db = get_db()
    c = db.execute("SELECT * FROM complaints WHERE id=? AND user_id=?",
                   (cid, session.get("user_id"))).fetchone()
    if not c:
        abort(404)
    if c["status"] != "Open":
        flash("The admin has already started on this complaint, so it cannot be withdrawn.", "error")
    else:
        db.execute("DELETE FROM complaints WHERE id=?", (cid,))
        db.commit()
        flash("Complaint withdrawn.", "success")
    return redirect(url_for("complaints"))


# ---------------- Zoo map ----------------
ENC_ICONS = {"Open": "🌳", "Cage": "🏠", "Aquarium": "🐠", "Aviary": "🕊️"}



# Emoji used to "draw" the animals on the visitor map (matched on words in the species name)
SPECIES_EMOJI = [
    ("lion", "🦁"), ("tiger", "🐯"), ("elephant", "🐘"), ("giraffe", "🦒"), ("zebra", "🦓"),
    ("monkey", "🐒"), ("langur", "🐒"), ("macaque", "🐒"), ("gorilla", "🦍"), ("orangutan", "🦧"),
    ("bear", "🐻"), ("panda", "🐼"), ("rhino", "🦏"), ("hippo", "🦛"), ("crocodile", "🐊"),
    ("alligator", "🐊"), ("snake", "🐍"), ("python", "🐍"), ("cobra", "🐍"), ("deer", "🦌"),
    ("antelope", "🦌"), ("wolf", "🐺"), ("fox", "🦊"), ("kangaroo", "🦘"), ("camel", "🐫"),
    ("leopard", "🐆"), ("cheetah", "🐆"), ("jaguar", "🐆"), ("panther", "🐆"), ("otter", "🦦"),
    ("sloth", "🦥"), ("horse", "🐴"), ("pony", "🐴"), ("donkey", "🐴"), ("cow", "🐄"), ("bull", "🐂"),
    ("buffalo", "🐃"), ("goat", "🐐"), ("sheep", "🐑"), ("rabbit", "🐇"), ("pig", "🐖"),
    ("penguin", "🐧"), ("owl", "🦉"), ("eagle", "🦅"), ("hawk", "🦅"), ("vulture", "🦅"),
    ("parrot", "🦜"), ("macaw", "🦜"), ("budgerigar", "🦜"), ("lovebird", "🦜"), ("cockatiel", "🦜"),
    ("peacock", "🦚"), ("peafowl", "🦚"), ("flamingo", "🦩"), ("pigeon", "🕊️"), ("dove", "🕊️"),
    ("duck", "🦆"), ("goose", "🦆"), ("swan", "🦢"), ("turkey", "🦃"), ("hen", "🐔"),
    ("chicken", "🐔"), ("rooster", "🐓"), ("turtle", "🐢"), ("tortoise", "🐢"), ("frog", "🐸"),
    ("fish", "🐠"), ("dog", "🐕"), ("cat", "🐈"), ("ostrich", "🐦"), ("emu", "🐦"),
]


def species_emoji(species, kind):
    words = set(re.findall(r"[a-z]+", (species or "").lower()))
    for key, em in SPECIES_EMOJI:
        if key in words:
            return em
    return "🐦" if kind == "Bird" else "🐾"


def visitor_map_layout(zones, favs):
    """Lays the enclosures out along one walking path: Entrance -> 1 -> 2 ... -> Exit.
    Stops alternate above and below the path; the empty side is filled with trees and ponds."""
    flat = []
    for zone, encs in zones.items():
        for e in encs:
            wild = any(a["category"] == "Wild" for a in e["animals"])
            flat.append((0 if wild or not e["animals"] else 1, zone, e["name"], e, wild))
    flat.sort(key=lambda t: (t[0], t[1].lower(), t[2].lower()))
    n, cols = len(flat), 4
    rows = max(1, -(-n // cols))
    xs, y0, gap = [185, 395, 605, 815], 250, 370
    stops, pts, decor = [], [], []
    cx = 40
    for r in range(rows):
        y = y0 + r * gap
        slots = list(range(r * cols, min(n, (r + 1) * cols)))
        order = xs if r % 2 == 0 else xs[::-1]
        d = 1 if r % 2 == 0 else -1
        pts.append((cx, y))
        for c in range(cols):
            i = r * cols + c
            x = order[c]
            above = c % 2 == 0
            if i < n:
                _, zone, _, e, wild = flat[i]
                sp = {}
                for a in e["animals"]:
                    sp[a["species"]] = sp.get(a["species"], 0) + 1
                top = sorted(sp, key=lambda k: (-sp[k], k))
                kinds = {a["species"]: a["kind"] for a in e["animals"]}
                nm = e["name"] if len(e["name"]) <= 19 else e["name"][:18].rstrip() + "…"
                tone = "sky" if e["type"] in ("Aviary", "Aquarium") else ("wild" if wild else "farm")
                stops.append({
                    "n": i + 1, "id": e["id"], "x": x, "y": y, "above": above, "name": nm,
                    "full": e["name"], "zone": zone, "tone": tone, "count": e["count"],
                    "emoji": [species_emoji(k, kinds[k]) for k in top[:3]] or [e["icon"]],
                    "species": ", ".join(top[:2]) + (" +" + str(len(top) - 2) if len(top) > 2 else ""),
                    "fav": any(a["id"] in favs for a in e["animals"]),
                    "crit": e["alert"], "work": e["work"]})
                decor.append((x, y + (95 if above else -95), (i * 3) % 5))
            else:
                decor.append((x, y - 95, i % 5))
                decor.append((x, y + 95, (i + 2) % 5))
        last = r == rows - 1
        if last:
            lx = order[len(slots) - 1] if slots else cx
            ex = min(960, lx + 110) if d == 1 else max(40, lx - 110)
        else:
            ex = 930 if d == 1 else 70
        pts.append((ex, y))
        cx = ex
    d_attr = "M " + " L ".join(f"{x} {y}" for x, y in pts)
    # vertical connectors between rows are consecutive points with the same x, so they join up
    return {"stops": stops, "path": d_attr, "decor": decor, "W": 1000,
            "H": y0 + (rows - 1) * gap + 235, "gate_in": (40, y0),
            "gate_out": pts[-1]}

@app.route("/zoo-map")
@login_required
def zoo_map():
    """A map of the zoo: enclosures grouped by zone, with the animals that live in each."""
    db = get_db()
    by_enc = {}
    for a in db.execute("SELECT * FROM animals WHERE COALESCE(life_status,'Alive')!='Deceased' "
                        "ORDER BY name"):
        by_enc.setdefault(a["enclosure_id"], []).append({
            "id": a["id"], "name": a["name"], "species": a["species"],
            "category": a["category"] or "Wild", "kind": a["kind"] or "Animal",
            "health": a["health_status"] or "Healthy",
            "image": url_for("static", filename="uploads/" + a["image"]) if a["image"] else ""})
    under_work = {r[0] for r in db.execute(
        "SELECT DISTINCT enclosure_id FROM maintenance WHERE status!='Completed'")}
    zones = {}
    for e in db.execute("SELECT * FROM enclosures ORDER BY location, name").fetchall():
        loc = (e["location"] or "").strip()
        zone = re.split(r"\s+[-–—]\s+", loc)[0].strip() or "Other areas"
        animals = by_enc.get(e["id"], [])
        cap = e["capacity"] or 0
        zones.setdefault(zone, []).append({
            "id": e["id"], "name": e["name"], "type": e["type"] or "Open",
            "icon": ENC_ICONS.get(e["type"], "🌳"), "capacity": cap, "count": len(animals),
            "over": bool(cap) and len(animals) > cap, "spot": loc, "animals": animals,
            "alert": any(x["health"] == "Critical" for x in animals),
            "work": e["id"] in under_work})
    placed = {e["id"] for z in zones.values() for e in z}
    unplaced = [x for k, v in by_enc.items() if k not in placed for x in v]
    zones_json = {str(e["id"]): e for z in zones.values() for e in z}
    if session.get("role") == "user":
        favs = {r[0] for r in db.execute("SELECT animal_id FROM favourites WHERE user_id=?",
                                         (session["user_id"],))}
        lay = visitor_map_layout(zones, favs)
        for e in zones_json.values():
            e["spot"] = ""            # visitors see the walking order, not the internal location text
        by_id = {st["id"]: st for st in lay["stops"]}
        for k, e in zones_json.items():
            e["num"] = by_id[int(k)]["n"] if int(k) in by_id else None
        return render_template("zoo_map_visitor.html", lay=lay, zones_json=zones_json, total=
                               sum(len(v) for v in by_enc.values()),
                               info=day_info(db, now_ist().date()))
    return render_template("zoo_map.html", zones=zones, unplaced=unplaced, zones_json=zones_json,
                           total=sum(len(v) for v in by_enc.values()),
                           info=day_info(db, now_ist().date()), is_visitor=session.get("role") == "user")


# ---------------- Daily task list ----------------
def staff_tasks(db, s, now):
    """What this staff member has to do today, from the data already in the system."""
    today, now_min = now.strftime("%Y-%m-%d"), minutes(now)
    out = {"feedings": [], "vet": [], "maint": [], "counter": None}
    logs = {r["feeding_id"]: r for r in db.execute(
        "SELECT feeding_id, served_at FROM feeding_log WHERE log_date=?", (today,))}
    for f in db.execute(
            "SELECT f.*, a.name AS animal, a.species FROM feeding f JOIN animals a "
            "ON a.id = f.animal_id WHERE f.staff_id=? AND COALESCE(a.life_status,'Alive')!='Deceased' "
            "ORDER BY f.feed_time, f.id", (s["id"],)):
        log, t = logs.get(f["id"]), parse_time(f["feed_time"])
        status = "served" if log else ("overdue" if t and minutes(t) < now_min else "pending")
        out["feedings"].append({
            "id": f["id"], "animal": f["animal"], "species": f["species"], "food": f["food"],
            "qty": f["quantity_kg"], "time": fmt_time(f["feed_time"]), "status": status,
            "served_at": fmt_time(log["served_at"]) if log else ""})
    if s["role"] == "Veterinarian":
        cutoff = (now.date() - timedelta(days=90)).isoformat()
        for a in db.execute("SELECT id, name, species, health_status FROM animals "
                            "WHERE COALESCE(life_status,'Alive')!='Deceased' ORDER BY name"):
            last = db.execute("SELECT vet_name, checkup_date FROM health WHERE animal_id=? "
                              "AND vet_name IS NOT NULL AND TRIM(vet_name) NOT IN ('', '—') "
                              "ORDER BY checkup_date DESC, id DESC LIMIT 1", (a["id"],)).fetchone()
            if not last or last["vet_name"].strip().lower() != (s["name"] or "").strip().lower():
                continue
            hs = a["health_status"] or "Healthy"
            if hs == "Critical":
                why, rank = "Critical – needs close watch", 0
            elif hs == "Under Treatment":
                why, rank = "Under treatment – follow up", 1
            elif (last["checkup_date"] or "") < cutoff:
                why, rank = f"Check-up due (last seen {fmt_date(last['checkup_date'])})", 2
            else:
                continue
            out["vet"].append({"id": a["id"], "name": a["name"], "species": a["species"], "why": why,
                               "rank": rank, "health": hs})
        out["vet"].sort(key=lambda x: (x["rank"], x["name"]))
    if s["role"] == "Maintenance":
        for m in db.execute(
                "SELECT m.*, e.name AS enclosure FROM maintenance m LEFT JOIN enclosures e "
                "ON e.id = m.enclosure_id WHERE m.status != 'Completed' "
                "ORDER BY CASE m.status WHEN 'In Progress' THEN 0 ELSE 1 END, m.work_date"):
            out["maint"].append({"id": m["id"], "enclosure": m["enclosure"] or "—", "what": m["description"],
                                 "status": m["status"], "date": fmt_date(m["work_date"])})
    if s["role"] == "Ticket Counter":
        rows = db.execute("SELECT * FROM bookings WHERE visit_date=? AND status='Booked' ORDER BY id",
                          (today,)).fetchall()
        out["counter"] = {
            "bookings": len(rows),
            "tickets": sum((r["adult"] or 0) + (r["child"] or 0) + (r["senior"] or 0) +
                           (r["student"] or 0) for r in rows),
            "to_collect": [{"id": r["id"], "code": r["code"], "total": r["total"]} for r in rows
                           if (r["pay_status"] or "Pending") == "Pending"]}
    fed = out["feedings"]
    out["summary"] = {
        "feed_total": len(fed), "feed_done": sum(1 for f in fed if f["status"] == "served"),
        "overdue": sum(1 for f in fed if f["status"] == "overdue"),
        "vet": len(out["vet"]), "maint": len(out["maint"])}
    return out


TASK_TEMPLATES = {
    "Zookeeper": [("Morning feeding round", "Prepare and serve today's feeding schedule for your animals."),
                  ("Clean feeding areas", "Clean the feeding bowls, trays and areas after each round.")],
    "Veterinarian": [("Daily health round", "Check animals that are critical or under treatment and update their health records.")],
    "Maintenance": [("Enclosure inspection", "Inspect enclosures and pathways and work on pending maintenance jobs.")],
    "Ticket Counter": [("Ticket counter duty", "Sell tickets, check booking codes and collect payments (cash or UPI).")],
    "Manager": [("Review the day's figures", "Check bookings, revenue and staff attendance for the day.")],
    "Administrator": [("Review accounts", "Review expenses, payroll and the day's collection.")]}
_last_assign = {"day": None}


def auto_assign_tasks(db, day):
    """Gives every staff member their standard duties for a date, ahead of the day. Safe to repeat."""
    ds, n = day.isoformat(), 0
    for st in db.execute("SELECT id, role, feeding_group FROM staff").fetchall():
        for title, text in TASK_TEMPLATES.get(st["role"], []):
            if st["role"] == "Zookeeper" and st["feeding_group"] in GROUPS and "feeding round" in title:
                text += f" Your group: {st['feeding_group']}."
            n += db.execute("INSERT OR IGNORE INTO assigned_tasks(staff_id,task_date,title,details,"
                            "assigned_by,created_at,auto) VALUES(?,?,?,?,?,?,1)",
                            (st["id"], ds, title, text, "System (auto)",
                             now_ist().strftime("%Y-%m-%d %H:%M"))).rowcount
    return n


@app.before_request
def assign_ahead():
    """Once a day: today's and tomorrow's standard duties are assigned in advance."""
    if request.endpoint in (None, "static"):
        return
    today = now_ist().date()
    if _last_assign["day"] != today:
        try:
            db = get_db()
            for i in (0, 1):
                auto_assign_tasks(db, today + timedelta(days=i))
            db.commit()
            _last_assign["day"] = today
        except sqlite3.Error:
            pass


def assigned_for(db, staff_id, days=2):
    today = now_ist().date()
    return db.execute("SELECT * FROM assigned_tasks WHERE staff_id=? AND task_date BETWEEN ? AND ? "
                      "ORDER BY task_date, id",
                      (staff_id, today.isoformat(), (today + timedelta(days=days - 1)).isoformat())
                      ).fetchall()


@app.route("/assign-tasks")
@login_required
@office_only
def assign_tasks():
    db, today = get_db(), now_ist().date()
    d = parse_date(request.args.get("date", "")) or today
    rows = db.execute("SELECT t.*, s.name, s.role FROM assigned_tasks t "
                      "JOIN staff s ON s.id = t.staff_id WHERE t.task_date=? ORDER BY s.name, t.id",
                      (d.isoformat(),)).fetchall()
    return render_template("assign_tasks.html", rows=rows, date=d.isoformat(), today=today.isoformat(),
                           can_edit=d >= today,
                           staff=db.execute("SELECT id, name, role FROM staff ORDER BY name").fetchall())


@app.route("/assign-tasks/add", methods=["POST"])
@login_required
@office_only
def assign_task_add():
    db, today = get_db(), now_ist().date()
    sid, d = request.form.get("staff_id", ""), parse_date(request.form.get("task_date", ""))
    title = " ".join(request.form.get("title", "").split())
    details = " ".join(request.form.get("details", "").split())[:300]
    back = redirect(url_for("assign_tasks", date=d.isoformat() if d else None))
    if not sid.isdigit() or not db.execute("SELECT 1 FROM staff WHERE id=?", (sid,)).fetchone():
        flash("Choose a staff member.", "error")
    elif not d or d < today:
        flash("Choose today or a later date - work is assigned before it is done.", "error")
    elif not 3 <= len(title) <= 80:
        flash("Give the task a short title (3 to 80 characters).", "error")
    else:
        cur = db.execute("INSERT OR IGNORE INTO assigned_tasks(staff_id,task_date,title,details,"
                         "assigned_by,created_at) VALUES(?,?,?,?,?,?)",
                         (int(sid), d.isoformat(), title, details, session["user"],
                          now_ist().strftime("%Y-%m-%d %H:%M")))
        db.commit()
        flash("Task assigned." if cur.rowcount else "That task is already assigned to this person "
              "for that day.", "success" if cur.rowcount else "error")
    return back


@app.route("/assign-tasks/auto", methods=["POST"])
@login_required
@office_only
def assign_task_auto():
    db, today = get_db(), now_ist().date()
    d = parse_date(request.form.get("task_date", ""))
    if not d or d < today:
        flash("Choose today or a later date.", "error")
        return redirect(url_for("assign_tasks"))
    n = auto_assign_tasks(db, d)
    db.commit()
    flash(f"{n} standard duty(ies) assigned for {fmt_date(d.isoformat())}." if n else
          "Everyone already has their standard duties for that day.", "success")
    return redirect(url_for("assign_tasks", date=d.isoformat()))


@app.route("/assign-tasks/<int:tid>/delete", methods=["POST"])
@login_required
@office_only
def assign_task_delete(tid):
    db = get_db()
    t = db.execute("SELECT * FROM assigned_tasks WHERE id=?", (tid,)).fetchone()
    if t and t["status"] == "Pending" and t["task_date"] >= now_ist().date().isoformat():
        db.execute("DELETE FROM assigned_tasks WHERE id=?", (tid,))
        db.commit()
        flash("Task removed.", "success")
    else:
        flash("Only tasks that are not done yet, today or later, can be removed.", "error")
    return redirect(url_for("assign_tasks", date=t["task_date"] if t else None))


@app.route("/tasks/assigned/<int:tid>/done", methods=["POST"])
@login_required
def assigned_done(tid):
    db = get_db()
    t = db.execute("SELECT * FROM assigned_tasks WHERE id=?", (tid,)).fetchone()
    if not t or session.get("role") != "staff" or t["staff_id"] != session.get("staff_id"):
        abort(403)
    if t["task_date"] > now_ist().date().isoformat():
        flash("This task is for a later day. You can mark it done on that day.", "error")
    elif t["status"] != "Done":
        db.execute("UPDATE assigned_tasks SET status='Done', done_at=? WHERE id=?",
                   (now_ist().strftime("%Y-%m-%d %H:%M"), tid))
        db.commit()
        flash("Task marked as done.", "success")
    return redirect(url_for("my_tasks"))


def tasks_page(db, s, team):
    now = now_ist()
    overview = None
    if team:
        overview = []
        for x in db.execute("SELECT * FROM staff ORDER BY name"):
            t = staff_tasks(db, x, now)["summary"]
            overview.append({"id": x["id"], "name": x["name"], "role": x["role"], **t})
    return render_template(
        "tasks.html", s=s, t=staff_tasks(db, s, now) if s else None, team=team, overview=overview,
        assigned=assigned_for(db, s["id"]) if s else [], today=now.date().isoformat(),
        staff_list=db.execute("SELECT id, name, role FROM staff ORDER BY name").fetchall() if team else [],
        now_text=f"{now.strftime('%A, %d %b %Y')}, {fmt_time(now.strftime('%H:%M'))} IST",
        back=request.full_path.rstrip("?"))


@app.route("/my-tasks")
@login_required
def my_tasks():
    if session.get("role") != "staff":
        return redirect(url_for("team_tasks") if session.get("role") in ("admin", "management")
                        else url_for("dashboard"))
    db = get_db()
    s = db.execute("SELECT * FROM staff WHERE id=?", (session.get("staff_id"),)).fetchone() \
        if session.get("staff_id") else None
    return tasks_page(db, s, False)


@app.route("/team-tasks")
@login_required
@office_only
def team_tasks():
    db = get_db()
    sid = request.args.get("staff", "")
    s = db.execute("SELECT * FROM staff WHERE id=?", (int(sid),)).fetchone() if sid.isdigit() else None
    return tasks_page(db, s, True)


# ---------------- Payroll ----------------
DEFAULT_SALARY = {"Zookeeper": 18000, "Veterinarian": 45000, "Maintenance": 15000,
                  "Ticket Counter": 14000, "Manager": 50000, "Administrator": 55000}


def can_pay_role(staff_role):
    """Nobody approves their own salary: the admin pays everyone except the Administrator,
    and the manager (management login) pays the Administrator."""
    me = session.get("role")
    return me == "management" if staff_role == "Administrator" else me == "admin"
PAY_MODES = ["Bank transfer", "Cash", "UPI"]


def month_label(m):
    return datetime.strptime(m + "-01", "%Y-%m-%d").strftime("%B %Y")


def valid_month(v, default):
    return v if v and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", v) else default


def ensure_staff_pay(db):
    """Every staff member has a salary record (a suggested amount by role until it is set)."""
    for s in db.execute("SELECT id, role FROM staff").fetchall():
        db.execute("INSERT OR IGNORE INTO staff_pay(staff_id, base_salary, allowance) VALUES(?,?,0)",
                   (s["id"], DEFAULT_SALARY.get(s["role"], 15000)))


def money_field(name, hi=1000000):
    """Reads a non-negative amount from the form; returns (value, error)."""
    raw = request.form.get(name, "").strip() or "0"
    try:
        v = round(float(raw), 2)
    except ValueError:
        return None, f"{name.capitalize()} must be a number."
    if v < 0 or v > hi:
        return None, f"{name.capitalize()} must be between 0 and {hi:,}."
    return v, None


def salary_expense_date(month, today):
    """A salary belongs to the month it was earned in: paying September's salary in October still
    counts in September (dated its last day, or today if that month is not over yet)."""
    first = datetime.strptime(month + "-01", "%Y-%m-%d").date()
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    return min(last, today).isoformat()


def pay_row(db, r, how):
    """Marks one payroll row as paid and records it in Expenses (category Salaries)."""
    now = now_ist()
    eid = db.execute("INSERT INTO expenses(expense_date, category, description, amount) "
                     "VALUES(?,?,?,?)",
                     (salary_expense_date(r["month"], now.date()), "Salaries",
                      f"Salary - {r['name']} - {month_label(r['month'])}", r["net"])).lastrowid
    db.execute("UPDATE payroll SET status='Paid', paid_at=?, paid_via=?, expense_id=? WHERE id=?",
               (now.strftime("%Y-%m-%d %H:%M"), how, eid, r["id"]))


@app.route("/payroll")
@login_required
@office_only
def payroll():
    db, cur = get_db(), now_ist().strftime("%Y-%m")
    ensure_staff_pay(db)
    db.commit()
    month = valid_month(request.args.get("month"), cur)
    rows = db.execute("SELECT * FROM payroll WHERE month=? ORDER BY name", (month,)).fetchall()
    missing = db.execute("SELECT COUNT(*) FROM staff WHERE id NOT IN "
                         "(SELECT staff_id FROM payroll WHERE month=?)", (month,)).fetchone()[0]
    months = []
    y, m = now_ist().year, now_ist().month
    for _ in range(12):
        months.append(f"{y:04d}-{m:02d}")
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    if month not in months:
        months.append(month)
    pend = [r for r in rows if r["status"] != "Paid"]
    return render_template(
        "payroll.html", rows=rows, month=month, month_name=month_label(month),
        months=[(x, month_label(x)) for x in sorted(months, reverse=True)],
        missing=missing, can_generate=month <= cur and missing > 0, future=month > cur,
        total=sum(r["net"] for r in rows), paid=sum(r["net"] for r in rows if r["status"] == "Paid"),
        pending=sum(r["net"] for r in pend), n_pending=len(pend), pay_modes=PAY_MODES,
        is_admin=session.get("role") == "admin", can_pay=can_pay_role,
        mine=[r for r in pend if can_pay_role(r["role"])],
        back=request.full_path.rstrip("?"))


@app.route("/payroll/generate", methods=["POST"])
@login_required
@admin_only
def payroll_generate():
    db, cur = get_db(), now_ist().strftime("%Y-%m")
    month = valid_month(request.form.get("month"), "")
    if not month or month > cur:
        flash("Payroll can only be generated for the current or an earlier month.", "error")
        return redirect(url_for("payroll"))
    ensure_staff_pay(db)
    added = 0
    for s in db.execute("SELECT s.id, s.name, s.role, p.base_salary, p.allowance FROM staff s "
                        "JOIN staff_pay p ON p.staff_id = s.id WHERE s.id NOT IN "
                        "(SELECT staff_id FROM payroll WHERE month=?)", (month,)).fetchall():
        base, allow = s["base_salary"] or 0, s["allowance"] or 0
        db.execute("INSERT INTO payroll(staff_id,name,role,month,base,allowance,bonus,deductions,net,"
                   "status) VALUES(?,?,?,?,?,?,0,0,?,'Pending')",
                   (s["id"], s["name"], s["role"], month, base, allow, base + allow))
        added += 1
    db.commit()
    flash(f"Payroll for {month_label(month)} created for {added} staff member(s).", "success")
    return redirect(url_for("payroll", month=month))


@app.route("/payroll/<int:pid>/adjust", methods=["POST"])
@login_required
@office_only
def payroll_adjust(pid):
    db = get_db()
    r = db.execute("SELECT * FROM payroll WHERE id=?", (pid,)).fetchone()
    if not r:
        abort(404)
    back = redirect(url_for("payroll", month=r["month"]))
    if not can_pay_role(r["role"]):
        flash("You cannot change this person's salary.", "error")
        return back
    if r["status"] == "Paid":
        flash("This salary is already paid and can no longer be changed.", "error")
        return back
    bonus, e1 = money_field("bonus")
    ded, e2 = money_field("deductions")
    if e1 or e2:
        flash(e1 or e2, "error")
        return back
    net = round(r["base"] + r["allowance"] + bonus - ded, 2)
    if net <= 0:
        flash("Deductions are too high: the net salary must be more than zero.", "error")
        return back
    note = " ".join(request.form.get("note", "").split())[:100]
    db.execute("UPDATE payroll SET bonus=?, deductions=?, net=?, note=? WHERE id=?",
               (bonus, ded, net, note or None, pid))
    db.commit()
    flash(f"{r['name']}: net salary is now ₹{net:,.2f}.", "success")
    return back


def _can_pay_month(month):
    return month <= now_ist().strftime("%Y-%m")


@app.route("/payroll/<int:pid>/pay", methods=["POST"])
@login_required
@office_only
def payroll_pay(pid):
    db = get_db()
    r = db.execute("SELECT * FROM payroll WHERE id=?", (pid,)).fetchone()
    if not r:
        abort(404)
    how = request.form.get("how", "")
    back = redirect(url_for("payroll", month=r["month"]))
    if not can_pay_role(r["role"]):
        flash("The Administrator's salary is paid by the manager; everyone else's is paid by the admin.",
              "error")
    elif r["status"] == "Paid":
        flash("Already paid.", "error")
    elif how not in PAY_MODES:
        flash("Choose how the salary was paid.", "error")
    elif not _can_pay_month(r["month"]):
        flash("A future month's salary cannot be paid yet.", "error")
    else:
        pay_row(db, r, how)
        db.commit()
        flash(f"Salary of ₹{r['net']:,.2f} paid to {r['name']} and added to Expenses.", "success")
    return back


@app.route("/payroll/pay-all", methods=["POST"])
@login_required
@office_only
def payroll_pay_all():
    db = get_db()
    month = valid_month(request.form.get("month"), "")
    how = request.form.get("how", "")
    if not month or how not in PAY_MODES or not _can_pay_month(month):
        flash("Choose a valid month and payment mode.", "error")
        return redirect(url_for("payroll"))
    rows = [r for r in db.execute("SELECT * FROM payroll WHERE month=? AND status!='Paid'",
                                  (month,)).fetchall() if can_pay_role(r["role"])]
    for r in rows:
        pay_row(db, r, how)
    db.commit()
    flash(f"Paid {len(rows)} salaries ({month_label(month)}), total "
          f"₹{sum(r['net'] for r in rows):,.2f}. Added to Expenses.", "success")
    return redirect(url_for("payroll", month=month))


@app.route("/payroll/salaries", methods=["GET"])
@login_required
@office_only
def payroll_salaries():
    db = get_db()
    ensure_staff_pay(db)
    db.commit()
    rows = db.execute("SELECT s.id, s.name, s.role, p.base_salary, p.allowance FROM staff s "
                      "JOIN staff_pay p ON p.staff_id = s.id ORDER BY s.name").fetchall()
    return render_template("payroll_salaries.html", rows=rows, can_edit=can_pay_role)


@app.route("/payroll/salaries/<int:sid>", methods=["POST"])
@login_required
@office_only
def payroll_set_salary(sid):
    db = get_db()
    st = db.execute("SELECT role FROM staff WHERE id=?", (sid,)).fetchone()
    if not st:
        abort(404)
    if not can_pay_role(st["role"]):
        flash("You cannot change this person's salary.", "error")
        return redirect(url_for("payroll_salaries"))
    base, e1 = money_field("base")
    allow, e2 = money_field("allowance")
    if e1 or e2 or not base:
        flash(e1 or e2 or "Base salary must be more than zero.", "error")
        return redirect(url_for("payroll_salaries"))
    ensure_staff_pay(db)
    db.execute("UPDATE staff_pay SET base_salary=?, allowance=? WHERE staff_id=?", (base, allow, sid))
    # salaries not paid yet follow the new amounts
    db.execute("UPDATE payroll SET base=?, allowance=?, net=ROUND(?+?+bonus-deductions, 2) "
               "WHERE staff_id=? AND status!='Paid'", (base, allow, base, allow, sid))
    db.commit()
    flash("Salary updated. Salaries not yet paid use the new amount; paid ones are unchanged.",
          "success")
    return redirect(url_for("payroll_salaries"))


@app.route("/payslip/<int:pid>")
@login_required
def payslip(pid):
    db = get_db()
    r = db.execute("SELECT * FROM payroll WHERE id=?", (pid,)).fetchone()
    role = session.get("role")
    if not r:
        abort(404)
    own = role == "staff" and session.get("staff_id") == r["staff_id"] and r["status"] == "Paid"
    if role not in ("admin", "management") and not own:
        return deny("payroll")
    staff = db.execute("SELECT * FROM staff WHERE id=?", (r["staff_id"],)).fetchone()
    return render_template("payslip.html", r=r, month_name=month_label(r["month"]), staff=staff)


@app.route("/my-payslips")
@login_required
def my_payslips():
    if session.get("role") != "staff":
        return deny("payroll")
    sid = session.get("staff_id")
    rows = get_db().execute(
        "SELECT * FROM payroll WHERE staff_id=? AND status='Paid' ORDER BY month DESC",
        (sid,)).fetchall() if sid else []
    return render_template("my_payslips.html", rows=rows, linked=bool(sid), month_label=month_label)


@app.route("/payroll/export.xlsx")
@login_required
@office_only
def payroll_export():
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font, PatternFill
    except ImportError:
        flash("Excel export needs the openpyxl package. Run: pip install openpyxl", "error")
        return redirect(url_for("payroll"))
    month = valid_month(request.args.get("month"), now_ist().strftime("%Y-%m"))
    rows = get_db().execute("SELECT * FROM payroll WHERE month=? ORDER BY name", (month,)).fetchall()
    wb = Workbook()
    ws = wb.active
    ws.title = "Payroll"
    ws["A1"] = f"Payroll - {month_label(month)}"
    ws["A1"].font = Font(bold=True, size=14)
    heads = ["Staff", "Role", "Base", "Allowance", "Bonus", "Deductions", "Net salary", "Status",
             "Paid on", "Paid by"]
    for i, h in enumerate(heads, 1):
        c = ws.cell(row=3, column=i, value=h)
        c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="2D6A4F")
    money = '"₹"#,##0.00'
    for n, r in enumerate(rows, 4):
        for col, v in enumerate([r["name"], r["role"], r["base"], r["allowance"], r["bonus"],
                                 r["deductions"]], 1):
            ws.cell(row=n, column=col, value=v)
        ws.cell(row=n, column=7, value=f"=C{n}+D{n}+E{n}-F{n}")
        for col, v in ((8, r["status"]), (9, r["paid_at"] or ""), (10, r["paid_via"] or "")):
            ws.cell(row=n, column=col, value=v)
        for col in range(3, 8):
            ws.cell(row=n, column=col).number_format = money
    end = 3 + len(rows)
    t = end + 1
    ws.cell(row=t, column=1, value="Total").font = Font(bold=True)
    for col in "CDEFG":
        c = ws[f"{col}{t}"]
        c.value = f"=SUM({col}4:{col}{end})" if rows else 0
        c.number_format, c.font = money, Font(bold=True)
    for col, w in zip("ABCDEFGHIJ", (24, 16, 14, 14, 14, 14, 16, 10, 18, 16)):
        ws.column_dimensions[col].width = w
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(buf, as_attachment=True, download_name=f"payroll-{month}.xlsx",
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

# ---------------- Sample (demo) data ----------------
def sample_counts(db):
    return {"tickets": db.execute("SELECT COUNT(*) FROM tickets WHERE sample=1").fetchone()[0],
            "expenses": db.execute("SELECT COUNT(*) FROM expenses WHERE sample=1").fetchone()[0],
            "revenue": db.execute("SELECT COALESCE(SUM(price),0) FROM tickets WHERE sample=1").fetchone()[0],
            "spent": db.execute("SELECT COALESCE(SUM(amount),0) FROM expenses WHERE sample=1").fetchone()[0]}


def clear_sample(db):
    db.execute("DELETE FROM tickets WHERE sample=1")
    db.execute("DELETE FROM visitors WHERE sample=1")
    db.execute("DELETE FROM expenses WHERE sample=1")


def make_sample(db, costs=True):
    """Walk-in tickets for every open day from the 1st of last month up to now (today gets the share
    of a normal day that has passed so far), plus ordinary running costs.  Every row is marked
    sample=1 so it can be removed again in one click."""
    rnd = random.Random(2026)
    today = now_ist().date()
    first = (today.replace(day=1) - timedelta(days=1)).replace(day=1)
    types, weights = ["Adult", "Child", "Senior", "Student"], [50, 20, 10, 20]
    d, tickets, days = first, 0, 0
    now = now_ist()
    while d <= today:
        st = zoo_status(db, d)
        if st["open"]:
            weekend = d.weekday() >= 5
            n = rnd.randint(170, 230) if weekend else rnd.randint(90, 125)
            if d == today:                       # only the part of today that has already happened
                o, c = minutes(parse_time(st["open_time"])), minutes(parse_time(st["close_time"]))
                share = 0 if c <= o else min(1, max(0, (now.hour * 60 + now.minute - o) / (c - o)))
                n = int(n * share)
            if n <= 0:
                d += timedelta(days=1)
                continue
            vid = db.execute("INSERT INTO visitors(name,phone,visit_date,sample) VALUES(?,?,?,1)",
                             (f"Sample walk-ins {fmt_date(d.isoformat())}", "—", d.isoformat())).lastrowid
            db.executemany(
                "INSERT INTO tickets(visitor_id,ticket_type,price,issue_date,sample) VALUES(?,?,?,?,1)",
                [(vid, t, TICKET_PRICES[t], d.isoformat())
                 for t in rnd.choices(types, weights, k=n)])
            tickets += n
            days += 1
        d += timedelta(days=1)
    if not costs:
        return tickets, days, 0
    spend = []

    def add(day, cat, text, lo, hi):
        if day < today:
            spend.append((day.isoformat(), cat, text, round(rnd.randint(lo, hi) / 50) * 50))
    d = first
    while d < today:
        if (d - first).days % 7 == 0:
            add(d, "Food", "Animal feed - weekly stock", 8500, 10500)
        if (d - first).days % 14 == 3:
            add(d, "Medicine", "Medicines and vaccines", 5500, 7000)
        if d.day == 5:
            add(d, "Utilities", "Electricity and water bill", 16000, 19000)
        if d.day in (10, 24):
            add(d, "Maintenance", "Enclosure repairs", 6000, 9000)
        if d.day in (8, 21):
            add(d, "Other", "Cleaning supplies and office costs", 2000, 3500)
        d += timedelta(days=1)
    db.executemany("INSERT INTO expenses(expense_date,category,description,amount,sample) "
                   "VALUES(?,?,?,?,1)", spend)
    return tickets, days, len(spend)


# Sample data is NOT part of the website. Use it only from the terminal:
#   python app.py sample-load     (adds demo tickets, no costs)
#   python app.py sample-load costs  (also adds demo running costs)
#   python app.py sample-clear    (removes all demo data)
#   python app.py add-visitors 150  (adds random visitors)
#   python app.py clear-visitors  (deletes ALL visitors, tickets, bookings, feedback)
#   python app.py clear-expenses  (deletes EVERY expense and payroll record)
def cli(cmd, opt=""):
    init_db()
    with app.app_context():
        db = get_db()
        if cmd == "sample-load":
            clear_sample(db)
            t, d, e = make_sample(db, costs=(opt == "costs"))
            print(f"Loaded {t} sample tickets over {d} days and {e} sample expenses.")
        elif cmd == "sample-clear":
            clear_sample(db)
            print("Sample data removed.")
        elif cmd == "add-visitors":
            n = add_random_visitors(db, int(opt or 200))
            print(f"Added {n} random visitors with tickets.")
        elif cmd == "clear-visitors":
            for t in ("tickets", "visitors", "bookings", "feedback"):
                db.execute(f"DELETE FROM {t}")
            print("All visitors, tickets, bookings and feedback deleted (sample data too).")
        elif cmd == "clear-expenses":
            db.execute("DELETE FROM expenses")
            db.execute("DELETE FROM payroll")
            print("All expenses and payroll records deleted.")
        else:
            print("Unknown command. Use sample-load, sample-clear or clear-expenses.")
            return
        db.commit()


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        cli(*sys.argv[1:3])
    else:
        init_db()
        app.run(debug=True)
