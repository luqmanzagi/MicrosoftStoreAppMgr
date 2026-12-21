import argparse
import json
import os
import random
import sys

DEFAULT_COUNT = 40

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INPUT_FILE = os.path.join(ROOT, "app_list", "app_2026-10-20.json")
OUTPUT_DIR = os.path.join(ROOT, "app_list")


def main():
    parser = argparse.ArgumentParser(
        description="Pick X random apps from app_list/app_2026-10-20.json."
    )
    parser.add_argument(
        "count",
        nargs="?",
        type=int,
        default=DEFAULT_COUNT,
        help=f"Number of apps to pick (default: {DEFAULT_COUNT})",
    )
    args = parser.parse_args()

    count = args.count
    if count <= 0:
        print("Error: count must be a positive integer")
        sys.exit(1)

    try:
        with open(INPUT_FILE, "r", encoding="utf-8") as f:
            apps = json.load(f)
    except FileNotFoundError:
        print(f"Error: File '{INPUT_FILE}' not found")
        sys.exit(1)
    except json.JSONDecodeError:
        print(f"Error: Invalid JSON in '{INPUT_FILE}'")
        sys.exit(1)

    if not isinstance(apps, list):
        print(f"Error: Expected a JSON array in '{INPUT_FILE}'")
        sys.exit(1)

    if count > len(apps):
        print(f"Error: requested {count} apps, but the list only has {len(apps)}")
        sys.exit(1)

    picked = random.sample(apps, count)

    output_file = os.path.join(OUTPUT_DIR, f"apps_{count}_random.json")
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump(picked, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"Picked {count} of {len(apps)} apps")
    print(f"Wrote {output_file}")


if __name__ == "__main__":
    main()
