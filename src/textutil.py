"""文字の扱いの小さな道具。"""


def one_line(value) -> str:
    """改行やそれに準じる文字をつぶして1行にする。メールの文字をそのまま出力すると、
    runner.py が読む「KAKEIBO_〜」の合図の行を、他人がメールで作れてしまうため。"""
    return " ".join(str(value).split())
