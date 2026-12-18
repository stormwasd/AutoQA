import argparse
from getpass import getpass

from sqlalchemy import select

from .auth import password_hash
from .db import User, transaction


def main():
    parser = argparse.ArgumentParser(description="管理 AutoQA 本地账号")
    parser.add_argument("command", choices=["user-add"])
    parser.add_argument("username")
    args = parser.parse_args()
    if not args.username.strip() or len(args.username) > 80:
        parser.error("用户名需要 1–80 个字符")
    password = getpass("密码（至少 12 个字符）: ")
    if not 12 <= len(password) <= 1024 or password != getpass("确认密码: "):
        parser.error("密码长度不符合要求或两次输入不同")
    with transaction() as db:
        if db.scalar(select(User.id).where(User.username == args.username.strip())):
            parser.error("账号已存在")
        db.add(User(username=args.username.strip(), password_hash=password_hash(password)))
    print("账号已创建")


if __name__ == "__main__":
    main()
