"""LifeOS 启动器：初始化数据库、必要时灌入演示数据，然后启动 Web 服务。

用法：
    python launch.py            # http://127.0.0.1:8848
    python launch.py --port 9000 --no-seed
"""
from __future__ import annotations

import argparse
import os
import sys

from lifeos import seed as seed_mod
from lifeos.db import DB_PATH, init_db

DEFAULT_PORT = int(os.environ.get("LIFEOS_PORT", "8848"))


def main() -> int:
    parser = argparse.ArgumentParser(description="启动 LifeOS Web App")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-seed", action="store_true", help="不自动灌入演示数据")
    parser.add_argument("--reload", action="store_true", help="开发模式热重载")
    parser.add_argument("--desktop-pet", action="store_true",
                        help="把宠物放到桌面上（会顺手在后台拉起 Web 服务）")
    args = parser.parse_args()

    init_db()
    if not args.no_seed:
        result = seed_mod.seed()
        if result.get("seeded"):
            print(f"[LifeOS] 已灌入演示数据：{result}")
        else:
            print(f"[LifeOS] 已有数据：{result.get('goals', 0)} 个目标，跳过 seed")

    print(f"[LifeOS] 数据库：{DB_PATH}")
    print(f"[LifeOS] 打开 http://{args.host}:{args.port}")

    if args.desktop_pet:
        # 桌宠自己会确保服务在线；这里先拉起来，省得宠物窗口等太久。
        from lifeos.desktop_pet import ServerManager, main as pet_main

        manager = ServerManager(args.port, allow_spawn=True)
        if not manager.is_up():
            print("[LifeOS] 后台启动 Web 服务…")
            ok, reason = manager.ensure()
            if not ok:
                print(f"[LifeOS] 服务启动失败：{reason}")
        return pet_main(["--port", str(args.port)])

    import uvicorn
    uvicorn.run(
        "lifeos.api:app", host=args.host, port=args.port,
        reload=args.reload, log_level="info",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
