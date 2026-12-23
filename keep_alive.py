"""Backward-compatible entrypoint. bot.py now hosts the aiohttp.web health server in-process."""
from bot import main

if __name__ == "__main__":
    main()
