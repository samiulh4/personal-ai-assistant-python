import sqlite3
from pathlib import Path

from dotenv import load_dotenv
from google import genai

# Load GEMINI_API_KEY from the project's .env file into the environment
load_dotenv()

MODEL = "gemini-3.5-flash-lite"

# --- SQLite setup: creates data/personal_ai_assistant.db in the project root on first run ---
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

print("AI Console Ready! Type 'exit' to quit.\n")

while True:
    user_input = input("You: ")
    if user_input.lower() in ["exit", "quit"]:
        break

    save_message("user", user_input)
    response = chat.send_message(user_input)
    save_message("ai", response.text)
    print(f"\nAI: {response.text}\n")

db.close()
