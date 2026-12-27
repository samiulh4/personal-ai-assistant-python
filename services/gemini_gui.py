import queue
import sqlite3
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

from dotenv import load_dotenv
from google import genai

# Load GEMINI_API_KEY from the project's .env file into the environment
load_dotenv()

MODEL = "gemini-3.5-flash-lite"

# --- SQLite setup: same database and table as the console version ---
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)
db = sqlite3.connect(DATA_DIR / "personal_ai_assistant.db")
db.execute("""
    CREATE TABLE IF NOT EXISTS ai_chat_messages (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        role       TEXT NOT NULL,          -- 'user' or 'ai'
        content    TEXT NOT NULL,
        model      TEXT NOT NULL,          -- Gemini model used in this chat
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )
""")
db.commit()


def save_message(role, content):
    # The ? placeholders keep the text safe from SQL injection
    db.execute(
        "INSERT INTO ai_chat_messages (role, content, model) VALUES (?, ?, ?)",
        (role, content, MODEL),
    )
    db.commit()


client = genai.Client()
chat = client.chats.create(model=MODEL)

# Replies travel from the background thread to the window through this queue
replies = queue.Queue()


def add_text(speaker, text, tag):
    chat_box.config(state="normal")
    chat_box.insert("end", f"{speaker}\n", tag)
    chat_box.insert("end", f"{text}\n\n")
    chat_box.config(state="disabled")
    chat_box.see("end")


def load_data():
    # Refill the table from the database, newest message first
    table.delete(*table.get_children())
    rows = db.execute(
        "SELECT id, role, content, model, created_at, updated_at"
        " FROM ai_chat_messages ORDER BY id DESC"
    ).fetchall()
    for row in rows:
        full_text[str(row[0])] = row[2]
        preview = " ".join(row[2].split())[:200]  # one line per row
        table.insert("", "end", iid=str(row[0]), values=(row[0], row[1], preview, *row[3:]))
    count_label.config(text=f"{len(rows)} messages")
    show_message()


def show_message(event=None):
    # Show the whole text of the selected row under the table
    selected = table.selection()
    detail_box.config(state="normal")
    detail_box.delete("1.0", "end")
    detail_box.insert("end", full_text[selected[0]] if selected else "Click a row to read the full message.")
    detail_box.config(state="disabled")


def ask_gemini(text):
    # Runs in a background thread so the window does not freeze while waiting
    try:
        replies.put(("ai", chat.send_message(text).text or "(empty reply)"))
    except Exception as error:
        replies.put(("error", str(error)))


def send(event=None):
    text = entry.get().strip()
    if not text or str(send_button["state"]) == "disabled":
        return

    entry.delete(0, "end")
    add_text("You", text, "user")
    save_message("user", text)
    send_button.config(state="disabled", text="Thinking...")
    threading.Thread(target=ask_gemini, args=(text,), daemon=True).start()
    root.after(100, check_reply)


def check_reply():
    try:
        role, text = replies.get_nowait()
    except queue.Empty:
        root.after(100, check_reply)
        return

    if role == "ai":
        save_message("ai", text)
        add_text("AI", text, "ai")
    else:
        add_text("Error", text, "error")
    send_button.config(state="normal", text="Send")


# --- Window ---
root = tk.Tk()
root.title("Personal AI Assistant")
root.geometry("900x600")

tabs = ttk.Notebook(root)
tabs.pack(fill="both", expand=True)

chat_tab = tk.Frame(tabs)
data_tab = tk.Frame(tabs)
tabs.add(chat_tab, text="  AI Chat  ")
tabs.add(data_tab, text="  Data  ")

# --- Tab 1: AI chat ---
# Pack the input row first so it stays visible when the window is made smaller
bottom = tk.Frame(chat_tab)
bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 10))

send_button = tk.Button(bottom, text="Send", width=12, command=send)
send_button.pack(side="right", padx=(8, 0))

entry = tk.Entry(bottom, font=("Segoe UI", 11))
entry.pack(side="left", fill="x", expand=True, ipady=5)
entry.bind("<Return>", send)
entry.focus()

chat_box = ScrolledText(chat_tab, wrap="word", font=("Segoe UI", 11), state="disabled")
chat_box.pack(fill="both", expand=True, padx=10, pady=10)
chat_box.tag_config("user", foreground="#1a5fb4", font=("Segoe UI", 11, "bold"))
chat_box.tag_config("ai", foreground="#26a269", font=("Segoe UI", 11, "bold"))
chat_box.tag_config("error", foreground="#c01c28", font=("Segoe UI", 11, "bold"))

# --- Tab 2: data stored in the database ---
toolbar = tk.Frame(data_tab)
toolbar.pack(fill="x", padx=10, pady=(10, 0))
tk.Button(toolbar, text="Refresh", width=12, command=load_data).pack(side="right")
count_label = tk.Label(toolbar)
count_label.pack(side="left")

detail_box = ScrolledText(data_tab, wrap="word", height=10, font=("Segoe UI", 11), state="disabled")
detail_box.pack(side="bottom", fill="x", padx=10, pady=(0, 10))

table_frame = tk.Frame(data_tab)
table_frame.pack(fill="both", expand=True, padx=10, pady=10)

columns = ("id", "role", "content", "model", "created_at", "updated_at")
table = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
for name, width in zip(columns, (50, 60, 350, 150, 130, 130)):
    table.heading(name, text=name)
    table.column(name, width=width, stretch=(name == "content"))

scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
table.configure(yscrollcommand=scrollbar.set)
scrollbar.pack(side="right", fill="y")
table.pack(side="left", fill="both", expand=True)
table.bind("<<TreeviewSelect>>", show_message)

full_text = {}  # row id -> complete message
# Reload every time a tab is opened, so new messages appear in the table
tabs.bind("<<NotebookTabChanged>>", lambda event: load_data())

root.mainloop()
db.close()
