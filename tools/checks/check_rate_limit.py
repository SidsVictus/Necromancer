import asyncio
from necromancer.github.client import GitHubClient

async def check():
    client = GitHubClient()
    try:
        resp = await client.request('GET', '/rate_limit')
        data = resp.json()
        search = data['resources']['search']
        core = data['resources']['core']
        print(f"Search: {search['remaining']}/{search['limit']}")
        print(f"Core: {core['remaining']}/{core['limit']}")
    finally:
        await client.close()

asyncio.run(check())
