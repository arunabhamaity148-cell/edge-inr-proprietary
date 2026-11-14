"""Compatibility alias: edge.strategies.main -> edge.strategist.main."""

import asyncio
from edge.strategist.main import *
from edge.strategist.main import main

if __name__ == "__main__":
    asyncio.run(main())
