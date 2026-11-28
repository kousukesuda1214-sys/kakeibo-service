"""
日次決算：進行中の締め期間の累計・予算比較をLINEに送る。GAS版のsendDailyReport()を移植。

■ 雛形化での変更点
- 締め期間（旧：16日〜翌月15日固定）の計算を periods.py に移し、CLOSING_DAY に合わせて
  自動計算するようにした。get_current_closing_period_info は他のファイルからの
  import互換のため、このファイルからも引き続き使える。
- 送信時間帯の終わり（旧：21時固定）を DAILY_REPORT_HOUR から2時間以内に変更。
- 前回サイクル同時点比の計算で、月末締めなどのときに日付計算が失敗する問題を回避。
- 送る曜日を選べるようにした（「設定」シートの「日次決算を送る曜日」）。毎日送らない設定のときは、
  前回の決算から2日以上空いた日に「前回からの利用」の行を足し、間の日の利用も分かるようにした。
- 「今日使える額（繰越込み）」の行を足した（2026/11）。
"""

from datetime import datetime, timedelta

from . import config, sheets_client, line_client
from .periods import get_current_closing_period_info, in_report_window  # noqa: F401（互換用の再公開）


def _parse_date(cell: str):
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(cell, fmt)
        except (ValueError, TypeError):
            continue
    return None


def _to_int(value) -> int:
    try:
        return int(str(value).replace(",", "").strip() or 0)
    except ValueError:
        return 0


def _weekdays() -> list[int]:
    """日次決算を送る曜日（1=月〜7=日）。"""
    value = getattr(config, "DAILY_REPORT_WEEKDAYS", [1, 2, 3, 4, 5, 6, 7])
    days = value if isinstance(value, (list, tuple)) else [value]
    return sorted({int(d) for d in days if str(d).isdigit() and 1 <= int(d) <= 7})


def _since_previous_line(records, today: datetime, previous: str | None) -> str:
    """前回の決算から2日以上空いていれば、「前回からの利用」の行を返す（空いていなければ空文字）。"""
    previous_date = _parse_date(previous) if previous else None
    if not previous_date or (today.date() - previous_date.date()).days < 2:
        return ""
    total = 0
    for row in records:
        if len(row) < 3:
            continue
        row_date = _parse_date(row[1])
        if row_date and previous_date.date() < row_date.date() <= today.date():
            total += _to_int(row[2])
    return f"🧾 前回（{previous_date.month}/{previous_date.day}）からの利用：{total:,}円\n"


def _mark_sent(today: datetime) -> None:
    sheets_client.set_last_daily_report_date(today.strftime("%Y/%m/%d"))


def _get_previous_period_to_date_total(records, period: dict) -> int:
    prev_start = period["previous_period_start"]
    prev_target_end = prev_start + timedelta(days=period["day_index_in_period"] - 1)

    total = 0
    for row in records:
        if len(row) < 3:
            continue
        row_date = _parse_date(row[1])
        if not row_date:
            continue
        if prev_start <= row_date <= prev_target_end:
            total += _to_int(row[2])
    return total


def _today_allowance_line(records, period: dict, period_budget: int, today: datetime) -> str:
    """
    今日使える額（2026/11 追加）。締め期間の予算を日数で割った額を1日分とし、
    前日までに使い残した分は今日に上乗せ、使いすぎた分は今日から引く。
    ＝「今日までの目安」−「締め期間の初日から前日までの利用」（「今日までの目安」と同じ丸め方）。
    「ログ」から毎回数え直すので、日次決算を毎日送らない設定でも、送らなかった日の分がそのまま繰り越される。
    締めをまたいでは繰り越さない（締めの翌日からは、新しい予算で数え直す）。
    """
    target_to_date = round(period_budget * period["day_index_in_period"] / period["days_in_period"])
    used_before_today = 0
    for row in records:
        if len(row) < 3:
            continue
        row_date = _parse_date(row[1])
        if row_date and period["period_start"].date() <= row_date.date() < today.date():
            used_before_today += _to_int(row[2])
    available = target_to_date - used_before_today
    if available >= 0:
        return f"🗓 今日使える額（繰越込み）：{available:,}円\n"
    return f"🗓 今日使える額（繰越込み）：なし（前日までに{abs(available):,}円使いすぎ）\n"


def build_report(today: datetime, previous: str | None = None):
    """previous：前回の日次決算を送った日（yyyy/mm/dd）。毎日送らない設定のときの「前回からの利用」に使う。"""
    period = get_current_closing_period_info(today)

    budget_info = sheets_client.get_monthly_budget(period["payment_month_date"])
    carry_forward_note = ""
    if not budget_info:
        auto_created = sheets_client.ensure_monthly_budget_row(period["payment_month_date"])
        if auto_created:
            budget_info = auto_created
            label = f"{period['payment_month_date'].year}年{period['payment_month_date'].month}月"
            carry_forward_note = (
                f"📋 直近の月と同じ予算（{auto_created['budget']:,}円）を{label}分として自動で追加しました。"
                f"金額が違う場合は「予算計画」シートのC列を書き換えてください。\n\n"
            )

    using_sample_budget = budget_info is None
    period_budget = budget_info["budget"] if budget_info else config.SAMPLE_BUDGET_AMOUNT

    records = sheets_client.get_log_records()
    today_spend = 0
    period_total = 0
    for row in records:
        if len(row) < 3:
            continue
        row_date = _parse_date(row[1])
        if not row_date:
            continue
        amount = _to_int(row[2])
        if period["period_start"] <= row_date <= today:
            period_total += amount
            if row_date.date() == today.date():
                today_spend = amount

    budget_to_date = round(period_budget * period["day_index_in_period"] / period["days_in_period"])
    budget_diff = budget_to_date - period_total
    remaining = period_budget - period_total
    avg_per_day = period_total / period["day_index_in_period"] if period["day_index_in_period"] > 0 else 0
    forecast = round(avg_per_day * period["days_in_period"])

    prev_total = _get_previous_period_to_date_total(records, period)
    vs_prev = period_total - prev_total
    vs_prev_line = (
        f"📆 前回サイクル同時点比：{'+' if vs_prev >= 0 else ''}{vs_prev:,}円（前回同時点は{prev_total:,}円）\n"
        if prev_total > 0 else ""
    )

    consumption_ratio = period_total / period_budget if period_budget > 0 else 0
    if consumption_ratio >= 1.2:
        alert_line = "🔴 予算を大幅にオーバーしています（120%以上）！見直しが必要です。\n\n"
    elif consumption_ratio >= 1.0:
        alert_line = "⚠️ 予算オーバーしています！\n\n"
    elif consumption_ratio >= 0.8:
        alert_line = "🟡 予算の80%を消化しました。そろそろ気をつけましょう。\n\n"
    elif consumption_ratio >= 0.5:
        alert_line = "🟢 予算の半分を消化しました。\n\n"
    else:
        alert_line = ""

    if using_sample_budget:
        label = f"{period['payment_month_date'].year}年{period['payment_month_date'].month}月"
        sample_note = (
            f"⚠️「予算計画」シートに{label}分の行が無いため、サンプル予算"
            f"（{config.SAMPLE_BUDGET_AMOUNT:,}円）で計算しています。実際の年月・予算額を入力してください。\n\n"
        )
    else:
        sample_note = carry_forward_note
        sheets_client.update_budget_actuals(budget_info["row"], period_total, period_budget - period_total)

    pace_line = (
        f"📊 ペース：予算より{budget_diff:,}円 余裕あり\n"
        if budget_diff >= 0 else
        f"📊 ペース：予算より{abs(budget_diff):,}円 押し気味\n"
    )
    remaining_line = (
        f"💰 締めまであと使える金額：{remaining:,}円\n"
        if remaining >= 0 else
        f"💸 予算超過額：{abs(remaining):,}円（締めの予算は使い切っています）\n"
    )

    message = (
        f"{sample_note}"
        f"{alert_line}"
        f"{today.month}月{today.day}日 日次決算\n"
        f"期間：{period['period_start'].month}/{period['period_start'].day}〜"
        f"（{period['closing_date'].month}/{period['closing_date'].day}締め）\n\n"
        f"💳 本日：{today_spend:,}円\n"
        f"{_since_previous_line(records, today, previous)}"
        f"📅 累計：{period_total:,}円　／　予算：{period_budget:,}円\n"
        f"🎯 今日までの目安：{budget_to_date:,}円\n"
        f"{_today_allowance_line(records, period, period_budget, today)}"
        f"{pace_line}"
        f"{remaining_line}"
        f"📈 このペースが続いた場合の締め時点予測：{forecast:,}円\n"
        f"{vs_prev_line}"
    ).strip()

    return message


def refresh_budget_actuals(now: datetime | None = None) -> bool:
    """「予算計画」の今の月の実績（E列）と差額（G列）を、「ログ」の今の数字に合わせる。
    日次決算を送るときにも更新しているが、日次決算を毎日送らない設定だと、送る日まで古いまま残っていた
    （2026/10 に、日曜だけ送る設定の人の実績が数日前のままだった）。
    その月の行が無い・数字が変わっていないときは、何も書き込まない。書き込んだら True を返す。"""
    now = now or datetime.now()
    period = get_current_closing_period_info(now)
    budget_info = sheets_client.get_monthly_budget(period["payment_month_date"])
    if not budget_info:
        return False
    period_total = 0
    for row in sheets_client.get_log_records():
        if len(row) < 3:
            continue
        row_date = _parse_date(row[1])
        if row_date and period["period_start"] <= row_date <= now:
            period_total += _to_int(row[2])
    if budget_info.get("actual") == period_total:
        return False
    sheets_client.update_budget_actuals(budget_info["row"], period_total, budget_info["budget"] - period_total)
    return True


def maybe_send_daily_report(now: datetime | None = None) -> bool:
    """送信時間帯に、その日まだ送っていなければ日次決算をLINEに送る。"""
    now = now or datetime.now()
    if now.isoweekday() not in _weekdays():
        return False
    if not in_report_window(now):
        return False
    previous = sheets_client.get_last_daily_report_date()
    if previous == now.strftime("%Y/%m/%d"):
        return False

    message = build_report(now, previous)
    line_client.send_line_message(message)
    _mark_sent(now)
    print("日次決算を送信しました")
    return True
