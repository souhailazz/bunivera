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
            await cur.execute("SELECT COUNT(*) FROM devises")
            devises_count = (await cur.fetchone())[0]
            
            await cur.execute("SELECT COUNT(*) FROM devise_lignes")
            lignes_count = (await cur.fetchone())[0]
            
            print(f"Devises: {devises_count}")
            print(f"Lignes: {lignes_count}")
            
            print("\nLatest 20 devises:")
            await cur.execute("""
                SELECT source_file, intitule, 
                       (SELECT count(*) FROM devise_lignes l WHERE l.devise_id = d.id) as lines
                FROM devises d
                ORDER BY d.id DESC
                LIMIT 20
            """)
            for row in await cur.fetchall():
                print(f"- {row[0]}: {row[1]} ({row[2]} lines)")

if __name__ == "__main__":
    asyncio.run(check())
