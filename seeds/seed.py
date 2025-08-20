
import json, sqlite3, time, bcrypt, os
DB_PATH = os.getenv("SQLITE_PATH", "chat.db")
def get_db():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn
def main():
    conn=get_db(); cur=conn.cursor()
    with open("seeds/users.json","r",encoding="utf-8") as f: users=json.load(f)
    for u in users:
        try:
            pw=bcrypt.hashpw(u["password"].encode(), bcrypt.gensalt()).decode()
            cur.execute("INSERT INTO users(username,display_name,password_hash,created_at) VALUES(?,?,?,?)",
                        (u["username"],u["display_name"],pw,int(time.time())))
        except: pass
    with open("seeds/messages.json","r",encoding="utf-8") as f: msgs=json.load(f)
    for m in msgs:
        cur.execute("INSERT INTO messages(sender,receiver,body,ts) VALUES(?,?,?,?)",
                    (m["sender"],m["receiver"],m["body"],int(time.time())))
    conn.commit(); conn.close(); print("Seeds inserted.")
if __name__=="__main__": main()
