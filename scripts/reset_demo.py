"""清空并重建演示数据（会删除 data/lifeos.db 中的全部记录）。

用法：
    python scripts/reset_demo.py --yes
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from lifeos import seed  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="重置 LifeOS 演示数据")
    parser.add_argument("--yes", action="store_true", help="确认清空本地数据")
    args = parser.parse_args()
    if not args.yes:
        print("这会清空 data/lifeos.db 的全部数据。确认请加 --yes")
        return 2
    result = seed.reset(confirm=True)
    print(f"已重置：{result['goals']} 个目标，{result['events']} 个日程，"
          f"{result['memories']} 条记忆，{result['pending_proposals']} 个待审提案")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
