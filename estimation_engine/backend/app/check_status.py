import asyncio
import os
import psycopg
from app.config import settings

async def check():
    conn_str = settings.database_url
    if "postgres" not in conn_str and os.environ.get("POSTGRES_HOST"):
         conn_str = conn_str.replace("127.0.0.1", os.environ.get("POSTGRES_HOST"))
    
    async with await psycopg.AsyncConnection.connect(conn_str) as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT status, count(*) FROM database_imports GROUP BY status")
            stats = await cur.fetchall()
            print("Import Status:")
            for s in stats:
                print(f"- {s[0]}: {s[1]}")
            
            await cur.execute("SELECT COUNT(*) FROM devises")
            devises_count = (await cur.fetchone())[0]
            print(f"\nDevises in DB: {devises_count}")

if __name__ == "__main__":
    asyncio.run(check())
