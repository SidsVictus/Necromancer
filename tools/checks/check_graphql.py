import asyncio
from necromancer.github.graphql_client import GraphQLClient

async def test():
    client = GraphQLClient()
    try:
        result = await client.fetch_repo('golang', 'go', ['Go'])
        if result:
            print("Stars:", result["stars"])
            print("Language:", result["language"])
            print("Archived:", result["archived"])
            print("Has README:", bool(result["readme"]))
            deps = result["deps"]
            print("Deps:", (deps[:100] if deps else "None") + "...")
            print("Issues:", len(result["issues"]))
            print("Rate limit cost:", result["rate_limit_cost"])
            print("Rate limit remaining:", result["rate_limit_remaining"])
        else:
            print("Failed to fetch")
    finally:
        await client.close()

asyncio.run(test())
