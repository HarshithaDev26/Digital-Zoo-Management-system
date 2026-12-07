"""Fills zoo.db with sample data. Run once:  python seed_data.py
WARNING: it clears the 11 zoo tables first (users are kept)."""
import sqlite3
from app import init_db, MODULES, DB

DATA = {
 # name, type, capacity, location
 "enclosures": [
  ("Savannah Plains", "Open", 20, "North Zone"),
  ("Tiger Territory", "Open", 6, "East Zone"),
  ("Lion Den", "Open", 8, "East Zone"),
  ("Elephant Paddock", "Open", 5, "North Zone"),
  ("Reptile House", "Cage", 30, "Central Zone"),
  ("Aquarium Hall", "Aquarium", 50, "West Zone"),
  ("Great Aviary", "Aviary", 60, "West Zone"),
  ("Primate Island", "Open", 15, "South Zone"),
  ("Bear Woods", "Open", 6, "South Zone"),
  ("Nocturnal House", "Cage", 20, "Central Zone"),
 ],
 # name, role, phone, assigned_area
 "staff": [
  ("Ramesh Kumar", "Zookeeper", "9845012345", "Lion Den"),
  ("Dr. Anita Sharma", "Veterinarian", "9845023456", "Veterinary Clinic"),
  ("Suresh Patil", "Zookeeper", "9845034567", "Tiger Territory"),
  ("Priya Nair", "Zookeeper", "9845045678", "Primate Island"),
  ("Dr. Arjun Rao", "Veterinarian", "9845056789", "Veterinary Clinic"),
  ("Mohan Das", "Maintenance", "9845067890", "North Zone"),
  ("Kavita Reddy", "Ticket Counter", "9845078901", "Main Gate"),
  ("Imran Khan", "Zookeeper", "9845089012", "Elephant Paddock"),
  ("Lakshmi Iyer", "Manager", "9845090123", "Administration"),
  ("Vijay Singh", "Maintenance", "9845101234", "South Zone"),
  ("Deepa Menon", "Ticket Counter", "9845112345", "Side Gate"),
  ("Rahul Verma", "Zookeeper", "9845123456", "Reptile House"),
 ],
 # name, species, age, gender, health_status, enclosure_id
 "animals": [
  ("Raja", "Bengal Tiger", 8, "Male", "Healthy", 2),
  ("Rani", "Bengal Tiger", 6, "Female", "Healthy", 2),
  ("Simba", "African Lion", 9, "Male", "Healthy", 3),
  ("Nala", "African Lion", 7, "Female", "Healthy", 3),
  ("Sheru", "African Lion", 4, "Male", "Under Treatment", 3),
  ("Gajraj", "Asian Elephant", 22, "Male", "Healthy", 4),
  ("Lakshmi", "Asian Elephant", 18, "Female", "Healthy", 4),
  ("Zara", "Zebra", 5, "Female", "Healthy", 1),
  ("Zeus", "Zebra", 6, "Male", "Healthy", 1),
  ("Gigi", "Giraffe", 7, "Female", "Healthy", 1),
  ("Tom", "Giraffe", 9, "Male", "Healthy", 1),
  ("Kaa", "Indian Rock Python", 5, "Male", "Healthy", 5),
  ("Cleo", "Mugger Crocodile", 12, "Female", "Healthy", 5),
  ("Rocky", "Mugger Crocodile", 14, "Male", "Under Treatment", 5),
  ("Mango", "Scarlet Macaw", 6, "Female", "Healthy", 7),
  ("Blue", "Blue-and-yellow Macaw", 4, "Male", "Healthy", 7),
  ("Paro", "Indian Peafowl", 3, "Male", "Healthy", 7),
  ("Bholu", "Sloth Bear", 10, "Male", "Healthy", 9),
  ("Bhuri", "Sloth Bear", 8, "Female", "Healthy", 9),
  ("Chimpu", "Chimpanzee", 11, "Male", "Healthy", 8),
  ("Mona", "Chimpanzee", 9, "Female", "Healthy", 8),
  ("Lulu", "Ring-tailed Lemur", 4, "Female", "Healthy", 10),
  ("Ollie", "Barn Owl", 3, "Male", "Critical", 10),
  ("Jaws", "Blacktip Reef Shark", 5, "Male", "Healthy", 6),
  ("Marina", "Green Sea Turtle", 20, "Female", "Healthy", 6),
 ],
 # animal_id, vet_name, diagnosis, treatment, date
 "health": [
  (5, "Dr. Anita Sharma", "Leg injury", "Antibiotics and rest", "2026-09-02"),
  (14, "Dr. Arjun Rao", "Skin infection", "Topical antifungal treatment", "2026-09-05"),
  (23, "Dr. Anita Sharma", "Wing fracture", "Surgery and splint", "2026-09-20"),
  (1, "Dr. Arjun Rao", "Routine checkup", "Rabies vaccination", "2026-08-10"),
  (2, "Dr. Arjun Rao", "Routine checkup", "Rabies vaccination", "2026-08-10"),
  (3, "Dr. Anita Sharma", "Routine checkup", "Deworming", "2026-08-14"),
  (4, "Dr. Anita Sharma", "Routine checkup", "Deworming", "2026-08-14"),
  (6, "Dr. Arjun Rao", "Foot care", "Nail trimming and foot soak", "2026-07-22"),
  (7, "Dr. Arjun Rao", "Routine checkup", "Vitamin supplements", "2026-07-22"),
  (10, "Dr. Anita Sharma", "Hoof overgrowth", "Hoof trimming", "2026-07-30"),
  (15, "Dr. Anita Sharma", "Feather plucking", "Diet change and enrichment", "2026-09-12"),
  (20, "Dr. Arjun Rao", "Mild cold", "Cough syrup and warm shelter", "2026-09-15"),
  (22, "Dr. Anita Sharma", "Routine checkup", "Parasite screening", "2026-09-18"),
  (24, "Dr. Arjun Rao", "Water quality stress", "Water treatment and monitoring", "2026-09-25"),
  (25, "Dr. Anita Sharma", "Shell check", "Calcium supplement", "2026-10-01"),
 ],
 # animal_id, food, quantity_kg, feed_time, staff_id
 "feeding": [
  (1, "Raw meat", 6.0, "09:00", 3), (2, "Raw meat", 5.0, "09:00", 3),
  (3, "Raw meat", 7.0, "10:00", 1), (4, "Raw meat", 5.5, "10:00", 1),
  (5, "Raw meat", 6.0, "10:00", 1), (6, "Hay and fruits", 120.0, "08:00", 8),
  (7, "Hay and fruits", 100.0, "08:00", 8), (8, "Grass and hay", 8.0, "08:30", 12),
  (9, "Grass and hay", 9.0, "08:30", 12), (10, "Acacia leaves", 15.0, "09:30", 12),
  (11, "Acacia leaves", 18.0, "09:30", 12), (12, "Rats and rabbits", 1.5, "16:00", 12),
  (13, "Fish and meat", 4.0, "16:30", 12), (15, "Seeds and fruits", 0.5, "08:00", 4),
  (18, "Honey and fruits", 3.0, "11:00", 4), (20, "Fruits and vegetables", 4.0, "11:30", 4),
  (21, "Fruits and vegetables", 3.5, "11:30", 4), (22, "Fruits and insects", 0.8, "17:00", 4),
  (24, "Fish", 2.5, "15:00", 12), (25, "Seaweed and jellyfish", 3.0, "15:30", 12),
 ],
 # name, phone, visit_date
 "visitors": [
  ("Aarav Mehta", "9900112233", "2026-09-28"), ("Diya Patel", "9900223344", "2026-09-28"),
  ("Rohan Gupta", "9900334455", "2026-09-29"), ("Sneha Joshi", "9900445566", "2026-09-29"),
  ("Karthik Subramanian", "9900556677", "2026-09-30"), ("Meera Pillai", "9900667788", "2026-09-30"),
  ("Arjun Nambiar", "9900778899", "2026-10-01"), ("Pooja Hegde", "9900889900", "2026-10-01"),
  ("Vikram Shetty", "9911001122", "2026-10-02"), ("Ananya Rao", "9911112233", "2026-10-02"),
  ("Siddharth Jain", "9911223344", "2026-10-03"), ("Neha Kulkarni", "9911334455", "2026-10-03"),
  ("Manoj Prasad", "9911445566", "2026-10-04"), ("Divya Bhat", "9911556677", "2026-10-04"),
  ("Faisal Ahmed", "9911667788", "2026-10-04"), ("Ritu Agarwal", "9911778899", "2026-10-05"),
  ("Harish Gowda", "9911889900", "2026-10-05"), ("Swati Desai", "9922001122", "2026-10-05"),
  ("Naveen Kumar", "9922112233", "2026-10-06"), ("Isha Kapoor", "9922223344", "2026-10-06"),
 ],
 # visitor_id, ticket_type, price, issue_date
 "tickets": [
  (1, "Adult", 100, "2026-09-28"), (2, "Child", 50, "2026-09-28"),
  (3, "Adult", 100, "2026-09-29"), (4, "Student", 60, "2026-09-29"),
  (5, "Adult", 100, "2026-09-30"), (6, "Senior", 70, "2026-09-30"),
  (7, "Student", 60, "2026-10-01"), (8, "Adult", 100, "2026-10-01"),
  (9, "Adult", 100, "2026-10-02"), (10, "Child", 50, "2026-10-02"),
  (11, "Student", 60, "2026-10-03"), (12, "Adult", 100, "2026-10-03"),
  (13, "Senior", 70, "2026-10-04"), (14, "Adult", 100, "2026-10-04"),
  (15, "Child", 50, "2026-10-04"), (16, "Adult", 100, "2026-10-05"),
  (17, "Adult", 100, "2026-10-05"), (18, "Student", 60, "2026-10-05"),
  (19, "Adult", 100, "2026-10-06"), (20, "Senior", 70, "2026-10-06"),
 ],
 # item_name, category, quantity, unit
 "inventory": [
  ("Raw meat", "Food", 250, "kg"), ("Hay bales", "Food", 400, "bales"),
  ("Fresh fruits", "Food", 180, "kg"), ("Fish", "Food", 90, "kg"),
  ("Bird seed mix", "Food", 120, "kg"), ("Antibiotics", "Medicine", 60, "boxes"),
  ("Rabies vaccine", "Medicine", 40, "vials"), ("Vitamin supplements", "Medicine", 75, "bottles"),
  ("Dewormer tablets", "Medicine", 100, "strips"), ("Cleaning disinfectant", "Equipment", 50, "litres"),
  ("Water hoses", "Equipment", 15, "pieces"), ("Safety gloves", "Other", 80, "pairs"),
 ],
 # enclosure_id, description, status, work_date
 "maintenance": [
  (2, "Repair fence near viewing area", "Completed", "2026-08-12"),
  (3, "Replace water trough", "Completed", "2026-08-25"),
  (4, "Pond cleaning and refill", "In Progress", "2026-10-02"),
  (5, "Heating system servicing", "In Progress", "2026-10-03"),
  (6, "Filter replacement in main tank", "Pending", "2026-10-10"),
  (7, "Net repair on aviary roof", "Pending", "2026-10-12"),
  (8, "Paint climbing structures", "Completed", "2026-09-10"),
  (9, "Fix drainage channel", "Completed", "2026-09-18"),
  (1, "Pathway repair for visitors", "In Progress", "2026-10-04"),
  (10, "Install new night lighting", "Pending", "2026-10-15"),
 ],
 # male_id, female_id, offspring, breed_date
 "breeding": [
  (1, 2, 2, "2024-03-15"), (3, 4, 3, "2023-08-20"), (6, 7, 1, "2022-11-05"),
  (9, 8, 1, "2024-06-10"), (20, 21, 1, "2025-01-18"), (11, 10, 1, "2025-04-02"),
  (18, 19, 2, "2024-09-12"),
 ],
 # animal_id, from_place, to_place, transfer_date, reason
 "transfers": [
  (1, "Mysuru Zoo", "Tiger Territory", "2021-05-10", "Breeding programme"),
  (2, "Nandankanan Zoo", "Tiger Territory", "2022-02-14", "Breeding programme"),
  (6, "Bannerghatta Rescue Centre", "Elephant Paddock", "2018-07-01", "Rescue and rehabilitation"),
  (3, "Chennai Zoo", "Lion Den", "2020-11-20", "Animal exchange"),
  (13, "Reptile House", "Veterinary Clinic", "2026-09-05", "Medical observation"),
  (23, "Nocturnal House", "Veterinary Clinic", "2026-09-20", "Surgery"),
  (17, "Hyderabad Zoo", "Great Aviary", "2024-03-03", "Animal exchange"),
  (25, "Chennai Marine Centre", "Aquarium Hall", "2019-06-15", "Rescue and rehabilitation"),
 ],
}

if __name__ == "__main__":
    init_db()
    db = sqlite3.connect(DB)
    db.execute("PRAGMA foreign_keys=OFF")
    total = 0
    for table in MODULES:                       # clear old data
        db.execute(f"DELETE FROM {table}")
        db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
    for table in MODULES:                       # insert in table order
        cols = [f[0] for f in MODULES[table]["fields"]]
        sql = f"INSERT INTO {table}({','.join(cols)}) VALUES({','.join('?'*len(cols))})"
        db.executemany(sql, DATA[table])
        print(f"{table:12s} {len(DATA[table])} records")
        total += len(DATA[table])
    db.commit()
    db.close()
    print(f"\nDone. {total} records added to {DB}")