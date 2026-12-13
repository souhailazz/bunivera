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
            await cur.execute("SELECT file_id, source_name, original_filename FROM files")
            rows = await cur.fetchall()
            for r in rows:
                print(f"{r[0]} | {r[1]} | {r[2]}")

if __name__ == "__main__":
    asyncio.run(check())
