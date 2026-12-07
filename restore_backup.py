"""从备份包恢复数据（加密包会先用系统钥匙串 / DPAPI 解开）。

用法：
    python restore_backup.py "D:\\研读备份\\yandu-20261202-101010.zip.enc" --out data

恢复前先关掉研读；恢复会覆盖同名文件。
"""

import argparse
from pathlib import Path

import backup


def main() -> None:
    parser = argparse.ArgumentParser(description="恢复研读备份包（.zip 或 .zip.enc）")
    parser.add_argument("file", help="备份文件路径")
    parser.add_argument("--out", default="data", help="恢复到哪个目录，默认 data/（研读的数据目录）")
    args = parser.parse_args()
    src = Path(args.file).expanduser()
    if not src.is_file():
        raise SystemExit(f"找不到备份文件：{src}")
    try:
        count = backup.restore(src, Path(args.out))
    except ValueError as e:
        raise SystemExit(f"恢复失败：{e}") from None
    print(f"已把 {count} 个文件恢复到 {Path(args.out).expanduser().resolve()}")
    print("如果研读正开着，先关掉再恢复，然后重新打开。")


if __name__ == "__main__":
    main()
