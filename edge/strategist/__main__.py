"""EDGE Strategist Module CLI entrypoint."""

import asyncio

from edge.strategist.main import main

if __name__ == "__main__":
    asyncio.run(main())
