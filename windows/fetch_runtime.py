"""Download a Windows Python 3.12 (with Tk, TLS, bz2, lzma) from conda-forge into a folder.
Usage: python fetch_runtime.py TARGET_DIR      (needs: pip install py-rattler)"""
import asyncio
import sys

from rattler import Platform, install, solve


async def main(target: str) -> None:
    records = await solve(
        sources=["conda-forge"],
        specs=["python=3.12", "tk", "vc14_runtime"],
        platforms=[Platform("win-64"), Platform("noarch")],
    )
    await install(records, target_prefix=target, platform=Platform("win-64"))
    print("runtime:", ", ".join(f"{r.name.normalized} {r.version}" for r in records if r.name.normalized in ("python", "tk")))


asyncio.run(main(sys.argv[1]))
