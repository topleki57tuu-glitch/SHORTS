import sqlite3

db_path = r"C:\Users\armen\.omniroute\storage.sqlite"
conn = sqlite3.connect(db_path)
cursor = conn.cursor()

def dump_table(table_name):
    print(f"\n--- Table: {table_name} ---")
    cursor.execute(f"SELECT * FROM {table_name}")
    rows = cursor.fetchall()
    # Get column names
    cursor.execute(f"PRAGMA table_info({table_name})")
    cols = [col[1] for col in cursor.fetchall()]
    print("Columns:", cols)
    for row in rows:
        print(row)

dump_table("api_keys")
dump_table("provider_connections")

conn.close()
