"""
全量初始化脚本，一次性运行。支持断点续传。

用法:
    python init_db.py              # 从头开始
    python init_db.py --start 5000 # 从第 5000 个 app 继续
"""
import gevent.monkey
gevent.monkey.patch_all()

import argparse
from steam_utils import get_app_list, get_product_info, _create_client
from db import init_db, insert_app, get_state, set_state
import config


def main(start_from=0):
    init_db()

    if start_from == 0:
        saved = get_state("init_progress")
        if saved:
            saved_val = int(saved)
            if saved_val > 0:
                print(f"Found saved progress: {saved_val}. Resume? (y/n)")
                choice = input().strip().lower()
                if choice == "y":
                    start_from = saved_val

    all_apps = get_app_list()
    total = len(all_apps)
    print(f"Total apps: {total}")

    client = _create_client()

    try:
        for i in range(start_from, total, config.CHUNK_SIZE):
            chunk = all_apps[i : i + config.CHUNK_SIZE]
            try:
                results = get_product_info(chunk, client=client)
                for app_id, data in results.items():
                    insert_app(app_id, data["name"], data["names"])

                progress = i + len(chunk)
                set_state("init_progress", str(progress))
                print(f"Progress: {progress}/{total}")
            except Exception as e:
                print(f"Error at index {i}: {e}")
                print(f"Restart with: python init_db.py --start {i}")
                break
    finally:
        client.disconnect()

    print("Initialization complete.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", type=int, default=0)
    args = parser.parse_args()
    main(start_from=args.start)
