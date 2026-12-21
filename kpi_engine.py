from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, time, timedelta
from typing import Any


def _timestamp(date_value: Any, time_value: Any = "00:00") -> datetime | None:
    if not date_value:
        return None
    try:
        date_text = str(date_value)[:10]
        time_text = str(time_value or "00:00")[:5]
        return datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M")
    except (TypeError, ValueError):
        return None


def _hours(start: datetime | None, end: datetime | None) -> float | None:
    if start is None or end is None:
        return None
    return (end - start).total_seconds() / 3600


def _average(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _is_yes(value: Any) -> bool:
    return str(value or "").strip().upper() in {"SIM", "S", "YES", "TRUE", "1"}


def _normalized_name(value: Any) -> str:
    return " ".join(str(value or "").strip().upper().split())


def canonical_machine_name(value: Any, config: dict) -> str:
    normalized = _normalized_name(value)
    aliases = {_normalized_name(alias): _normalized_name(target) for alias, target in config.get("aliases_maquinas", {}).items()}
    return aliases.get(normalized, normalized)


def _month_for(record: dict, key: str) -> int | None:
    value = record.get(key)
    if not value:
        return None
    try:
        parsed = date.fromisoformat(str(value)[:10])
        return parsed.month
    except ValueError:
        return None


def _year_for(record: dict, key: str) -> int | None:
    value = record.get(key)
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10]).year
    except ValueError:
        return None


def _order_maintainers(order: dict) -> list[str]:
    names = order.get("manutentores") or ([order.get("manutentor")] if order.get("manutentor") else [])
    return list(dict.fromkeys(_normalized_name(name) for name in names if _normalized_name(name)))


def _attendance_sessions(order: dict, worker_name: str) -> list[dict]:
    sessions = order.get("atendimentos")
    if isinstance(sessions, list):
        return [session for session in sessions if _normalized_name(session.get("manutentor")) == worker_name]
    if worker_name not in _order_maintainers(order):
        return []
    if not order.get("data_inicio"):
        return []
    return [{
        "manutentor": worker_name,
        "status": "concluido" if order.get("status") == "fechada" else "em_andamento",
        "data_inicio": order.get("data_inicio"),
        "hora_inicio": order.get("hora_inicio"),
        "data_fim": order.get("data_fechamento"),
        "hora_fim": order.get("hora_fechamento"),
        "turno_inicio": order.get("turno_abertura"),
    }]


def _attendance_interval(session: dict, start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
    session_start = _timestamp(session.get("data_inicio"), session.get("hora_inicio"))
    session_end = _timestamp(session.get("data_fim"), session.get("hora_fim"))
    if session_end is None and session.get("status") == "em_andamento":
        session_end = datetime.now().astimezone().replace(tzinfo=None)
    if session_start is None or session_end is None or session_end <= session_start:
        return None
    clipped_start = max(session_start, start)
    clipped_end = min(session_end, end)
    return (clipped_start, clipped_end) if clipped_start < clipped_end else None


def _opening_shift(order: dict, config: dict) -> int | None:
    opened_at = _timestamp(order.get("data_abertura"), order.get("hora_abertura"))
    if opened_at is None:
        return None
    starts = config.get("turnos_abertura", [])
    applicable = []
    for shift in starts:
        shift_start = _timestamp("2000-01-01", shift.get("inicio"))
        if shift_start is not None and shift_start.time() <= opened_at.time():
            applicable.append(shift)
    if applicable:
        return int(max(applicable, key=lambda shift: shift["inicio"]) ["id"])
    return int(starts[-1]["id"]) if starts else None


def classify_opening_shift(order: dict, config: dict) -> int | None:
    return _opening_shift(order, config)


def _order_elapsed(order: dict, start_date: str, start_time: str, end_date: str, end_time: str) -> float | None:
    return _hours(
        _timestamp(order.get(start_date), order.get(start_time)),
        _timestamp(order.get(end_date), order.get(end_time)),
    )


def _now() -> datetime:
    return datetime.now().astimezone().replace(tzinfo=None)


def _merge_intervals(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def order_timeline(order: dict, now: datetime | None = None) -> dict:
    """Break an order into initial wait, shift-handoff wait and active time (minute resolution).

    Open orders are measured up to `now`, so the figures update as the order progresses.
    All values are in hours; None means the needed timestamps are missing or inconsistent.
    """
    now = now or _now()
    opened = _timestamp(order.get("data_abertura"), order.get("hora_abertura"))
    started = _timestamp(order.get("data_inicio"), order.get("hora_inicio"))
    closed = _timestamp(order.get("data_fechamento"), order.get("hora_fechamento"))
    result = {
        "abertura": opened, "inicio": started, "fim": closed, "encerrada": closed is not None,
        "chegada_h": None, "atuacao_h": None, "espera_turno_h": None, "total_h": None, "espera_agora_h": None,
    }
    if opened is None:
        return result
    horizon = closed or now
    if horizon < opened:
        return result
    result["total_h"] = _hours(opened, horizon)
    if closed is None and order.get("status") in {"aberta", "aguardando_retomada"}:
        waiting_from = opened
        if order.get("status") == "aguardando_retomada":
            handoffs = [_timestamp(s.get("data_fim"), s.get("hora_fim")) for s in order.get("atendimentos") or []]
            waiting_from = max([moment for moment in handoffs if moment] or [opened])
        result["espera_agora_h"] = max(0.0, _hours(waiting_from, now) or 0.0)

    raw_sessions = order.get("atendimentos")
    intervals: list[tuple[datetime, datetime]] = []
    if isinstance(raw_sessions, list) and raw_sessions:
        sessions = [s for s in raw_sessions if s.get("atendimento_tecnico", True)] or raw_sessions
        for session in sessions:
            session_start = _timestamp(session.get("data_inicio"), session.get("hora_inicio"))
            session_end = _timestamp(session.get("data_fim"), session.get("hora_fim"))
            if session_end is None and session.get("status") == "em_andamento":
                session_end = horizon
            if session_start is not None and session_end is not None:
                session_end = min(session_end, horizon)
                if session_end > session_start:
                    intervals.append((max(session_start, opened), session_end))
        starts = [moment for moment in (_timestamp(s.get("data_inicio"), s.get("hora_inicio")) for s in sessions) if moment]
        if started is None and starts:
            started = min(starts)
            result["inicio"] = started
    elif started is not None:
        intervals.append((started, horizon))
    if started is None:
        return result
    if started >= opened:
        result["chegada_h"] = _hours(opened, started)
    if closed is not None and closed < started:
        return result
    active = _merge_intervals([(max(s, started), e) for s, e in intervals if e > started])
    active_hours = sum((e - s).total_seconds() for s, e in active) / 3600
    result["atuacao_h"] = active_hours
    result["espera_turno_h"] = max(0.0, (_hours(started, horizon) or 0.0) - active_hours) if started >= opened else None
    return result


def _time_composition(orders: list[dict], now: datetime | None = None) -> dict:
    parts = {"espera_inicial": 0.0, "espera_turno": 0.0, "atuacao": 0.0}
    for order in orders:
        timeline = order_timeline(order, now)
        if timeline["chegada_h"] is not None:
            parts["espera_inicial"] += timeline["chegada_h"]
        elif timeline["espera_agora_h"] is not None and timeline["inicio"] is None:
            parts["espera_inicial"] += timeline["espera_agora_h"]
        parts["espera_turno"] += timeline["espera_turno_h"] or 0.0
        parts["atuacao"] += timeline["atuacao_h"] or 0.0
    return parts


def _valid(value: float | None) -> bool:
    return value is not None and value >= 0


def _period_bounds(year: int, month: int | None) -> tuple[datetime, datetime]:
    if month is None:
        return datetime(year, 1, 1), datetime(year + 1, 1, 1)
    next_month = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return datetime(year, month, 1), datetime.combine(next_month, time.min)


def _time_from_text(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


def _shift_interval(worker: dict, workday: date, config: dict) -> tuple[datetime, datetime] | None:
    active_months = worker.get("ativo_meses", [])
    if workday.month not in active_months:
        return None
    shifts = {shift["id"]: shift for shift in config.get("turnos", [])}
    assignments = worker.get("turno_meses", [])
    if len(assignments) < workday.month:
        return None
    shift = shifts.get(assignments[workday.month - 1])
    if shift is None or workday.weekday() not in shift.get("dias_semana", []):
        return None
    shift_start = datetime.combine(workday, _time_from_text(shift["inicio"]))
    shift_end = datetime.combine(workday, _time_from_text(shift["fim"]))
    if shift_end <= shift_start:
        shift_end += timedelta(days=1)
    holidays = set(config.get("feriados", []))
    if workday.isoformat() in holidays:
        return None
    return shift_start, shift_end


def _work_intervals_for_period(worker: dict, start: datetime, end: datetime, config: dict) -> list[tuple[datetime, datetime]]:
    intervals = []
    current_day = (start.date() - timedelta(days=1))
    last_day = end.date()
    while current_day <= last_day:
        interval = _shift_interval(worker, current_day, config)
        if interval:
            clipped_start = max(interval[0], start)
            clipped_end = min(interval[1], end)
            if clipped_start < clipped_end:
                intervals.append((clipped_start, clipped_end))
        current_day += timedelta(days=1)
    return intervals


def _record_interval(record: dict, start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
    interval_start = _timestamp(record.get("data_inicio"), record.get("hora_inicio"))
    interval_end = _timestamp(record.get("data_fechamento"), record.get("hora_fechamento"))
    if interval_start is None or interval_end is None or interval_end <= interval_start:
        return None
    clipped_start = max(interval_start, start)
    clipped_end = min(interval_end, end)
    return (clipped_start, clipped_end) if clipped_start < clipped_end else None


def _preventive_interval(record: dict, start: datetime, end: datetime) -> tuple[datetime, datetime] | None:
    interval_start = _timestamp(record.get("data_inicio"), record.get("hora_inicio"))
    interval_end = _timestamp(record.get("data_fim"), record.get("hora_fim"))
    if interval_start is None or interval_end is None or interval_end <= interval_start:
        return None
    clipped_start = max(interval_start, start)
    clipped_end = min(interval_end, end)
    return (clipped_start, clipped_end) if clipped_start < clipped_end else None


def _intersections(interval: tuple[datetime, datetime], schedule: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    result = []
    for shift_start, shift_end in schedule:
        overlap_start = max(interval[0], shift_start)
        overlap_end = min(interval[1], shift_end)
        if overlap_start < overlap_end:
            result.append((overlap_start, overlap_end))
    return result


def _union_hours(intervals: list[tuple[datetime, datetime]]) -> float:
    if not intervals:
        return 0.0
    ordered = sorted(intervals, key=lambda interval: interval[0])
    union_start, union_end = ordered[0]
    total_seconds = 0.0
    for interval_start, interval_end in ordered[1:]:
        if interval_start <= union_end:
            union_end = max(union_end, interval_end)
        else:
            total_seconds += (union_end - union_start).total_seconds()
            union_start, union_end = interval_start, interval_end
    total_seconds += (union_end - union_start).total_seconds()
    return total_seconds / 3600


def _selected_orders(orders: list[dict], year: int, month: int | None) -> list[dict]:
    return [
        order for order in orders
        if _year_for(order, "data_abertura") == year
        and (month is None or _month_for(order, "data_abertura") == month)
    ]


def _closed_in_period(orders: list[dict], year: int, month: int | None) -> list[dict]:
    return [
        order for order in orders
        if _year_for(order, "data_fechamento") == year
        and (month is None or _month_for(order, "data_fechamento") == month)
    ]


def _machine_statistics(orders: list[dict], config: dict, year: int) -> dict:
    excluded = {_normalized_name(name) for name in config.get("maquinas_fora_indicador", [])}
    by_machine: dict[str, dict] = {}
    month_hours: dict[int, dict[str, float]] = {}
    machine_months: dict[str, set[int]] = {}
    months_with_orders = set()
    for order in orders:
        month = _month_for(order, "data_abertura")
        machine = canonical_machine_name(order.get("maquina_kpi") or order.get("maquina"), config)
        if month is None or not machine:
            continue
        months_with_orders.add(month)
        machine_months.setdefault(machine, set()).add(month)
        machine_stats = by_machine.setdefault(machine, {
            "maquina": machine,
            "os": 0,
            "os_parada": 0,
            "horas_parada": 0.0,
            "chegadas": [],
            "atuacoes": [],
            "esperas_turno": [],
            "prioridade_alta": 0,
        })
        machine_stats["os"] += 1
        if str(order.get("prioridade", "")).strip().upper() == "ALTA":
            machine_stats["prioridade_alta"] += 1
        timeline = order_timeline(order)
        response_hours = timeline["chegada_h"]
        execution_hours = timeline["atuacao_h"] if timeline["encerrada"] else None
        if _valid(response_hours):
            machine_stats["chegadas"].append(response_hours)
        if _valid(execution_hours):
            machine_stats["atuacoes"].append(execution_hours)
        if timeline["encerrada"] and _valid(timeline["espera_turno_h"]):
            machine_stats["esperas_turno"].append(timeline["espera_turno_h"])
        if not _is_yes(order.get("parada")):
            continue
        stoppage_hours = timeline["total_h"]
        if not _valid(stoppage_hours):
            continue
        machine_stats["os_parada"] += 1
        machine_stats["horas_parada"] += stoppage_hours
        month_hours.setdefault(month, {})[machine] = month_hours.setdefault(month, {}).get(machine, 0.0) + stoppage_hours

    ranked = sorted(by_machine.values(), key=lambda item: (-item["horas_parada"], -item["os_parada"], item["maquina"].casefold()))
    total_stoppage = sum(item["horas_parada"] for item in ranked)
    cumulative = 0.0
    for item in ranked:
        item["percentual_total"] = item["horas_parada"] / total_stoppage if total_stoppage else 0.0
        item["percentual_acumulado"] = cumulative + item["percentual_total"]
        item["classificacao"] = "Crítica" if total_stoppage and cumulative < 0.8 else "Demais"
        item_months = machine_months.get(_normalized_name(item["maquina"]), set())
        item_available_hours = sum(monthrange(year, month)[1] * 24 for month in item_months)
        item["indice_parada"] = item["horas_parada"] / item_available_hours if item_available_hours else None
        item["disponibilidade"] = max(0.0, 1 - item["indice_parada"]) if item["indice_parada"] is not None else None
        item["atuacao_media_horas"] = _average(item.pop("atuacoes"))
        item["chegada_media_horas"] = _average(item.pop("chegadas"))
        item["espera_turno_media_horas"] = _average(item.pop("esperas_turno"))
        item["os_por_mes"] = item["os"] / 12
        item["prioridade_alta_percentual"] = item.pop("prioridade_alta") / item["os"] if item["os"] else 0.0
        item["no_indice_oficial"] = _normalized_name(item["maquina"]) not in excluded
        cumulative += item["percentual_total"]

    official_hours = sum(item["horas_parada"] for item in ranked if item["no_indice_oficial"])
    available_hours = sum(monthrange(year, month)[1] * 24 for month in months_with_orders)
    heatmap_machines = [item["maquina"] for item in ranked[:12]]
    heatmap = [
        {"maquina": machine, "meses": [round(month_hours.get(month, {}).get(machine, 0.0), 2) for month in range(1, 13)]}
        for machine in heatmap_machines
    ]
    return {
        "ranking": ranked,
        "heatmap": heatmap,
        "horas_parada_total": total_stoppage,
        "horas_parada_indice": official_hours,
        "horas_disponiveis_indice": available_hours,
        "indice_parada": official_hours / available_hours if available_hours else None,
        "meses_com_os": sorted(months_with_orders),
    }


def _shift_statistics(orders: list[dict], config: dict, year: int) -> dict:
    excluded = {_normalized_name(name) for name in config.get("maquinas_fora_indicador", [])}
    shifts = config.get("turnos", [])
    result = []
    monthly_result = []
    month_order_counts = {month: sum(1 for order in orders if _month_for(order, "data_abertura") == month) for month in range(1, 13)}
    for shift in shifts:
        shift_id = shift["id"]
        if not isinstance(shift_id, int):
            continue
        shift_orders = [order for order in orders if isinstance(shift_id, int) and _opening_shift(order, config) == shift_id]
        timelines = [(order, order_timeline(order)) for order in shift_orders]
        response_values = [tl["chegada_h"] for _, tl in timelines if _valid(tl["chegada_h"])]
        execution_values = [tl["atuacao_h"] for _, tl in timelines if tl["encerrada"] and _valid(tl["atuacao_h"])]
        handoff_values = [tl["espera_turno_h"] for _, tl in timelines if tl["encerrada"] and _valid(tl["espera_turno_h"])]
        total_values = [tl["total_h"] for _, tl in timelines if tl["encerrada"] and _valid(tl["total_h"])]
        stop_hours = sum(
            tl["total_h"] for order, tl in timelines
            if _is_yes(order.get("parada"))
            and _normalized_name(order.get("maquina")) not in excluded
            and _valid(tl["total_h"])
        )
        active_months = {month for month, count in month_order_counts.items() if count}
        available_hours = sum(_shift_month_hours(year, month, shift, config) for month in active_months)
        shift_count = sum(1 for order in orders if _opening_shift(order, config) == shift.get("id"))
        shift_high_priority = sum(1 for order in shift_orders if str(order.get("prioridade", "")).strip().upper() == "ALTA")
        result.append({
            "turno": shift["nome"],
            "id": shift["id"],
            "os": shift_count,
            "percentual_os": shift_count / len(orders) if orders else 0.0,
            "os_parada": sum(1 for order in shift_orders if _is_yes(order.get("parada"))),
            "horas_parada": stop_hours,
            "horas_disponiveis": available_hours,
            "indice_parada": stop_hours / available_hours if available_hours else None,
            "chegada_media_horas": _average(response_values),
            "atuacao_media_horas": _average(execution_values),
            "espera_turno_media_horas": _average(handoff_values),
            "tempo_total_medio_horas": _average(total_values),
            "prioridade_alta_percentual": shift_high_priority / shift_count if shift_count else 0.0,
        })
        for month in range(1, 13):
            monthly_orders = [order for order in shift_orders if _month_for(order, "data_abertura") == month]
            monthly_stop = sum(
                value for order in monthly_orders
                if _is_yes(order.get("parada"))
                and _normalized_name(order.get("maquina")) not in excluded
                and _valid(value := order_timeline(order)["total_h"])
            )
            monthly_available = _shift_month_hours(year, month, shift, config)
            monthly_result.append({
                "mes": month,
                "turno": shift["nome"],
                "os": len(monthly_orders),
                "horas_parada": monthly_stop,
                "horas_disponiveis": monthly_available,
                "indice_parada": monthly_stop / monthly_available if monthly_orders and monthly_available else None,
            })

    weekday_names = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]
    weekday_counts = [0] * 7
    weekday_shift_counts = [{str(shift["id"]): 0 for shift in shifts if isinstance(shift["id"], int)} for _ in range(7)]
    hour_counts = [0] * 24
    hour_shift_counts = [{str(shift["id"]): 0 for shift in shifts if isinstance(shift["id"], int)} for _ in range(24)]
    registration_days = set()
    for order in orders:
        opened_at = _timestamp(order.get("data_abertura"), order.get("hora_abertura"))
        if opened_at is None:
            continue
        weekday_counts[opened_at.weekday()] += 1
        hour_counts[opened_at.hour] += 1
        shift_id = order.get("turno_abertura") or _opening_shift(order, config)
        if shift_id is not None and str(shift_id) in weekday_shift_counts[opened_at.weekday()]:
            weekday_shift_counts[opened_at.weekday()][str(shift_id)] += 1
            hour_shift_counts[opened_at.hour][str(shift_id)] += 1
        registration_days.add(opened_at.date())
    weekday_occurrences = [sum(1 for day in _days_of_year(year) if day.weekday() == weekday) for weekday in range(7)]
    weekdays = [
        {
            "dia": weekday_names[index],
            "os": count,
            "media_por_dia": count / weekday_occurrences[index] if weekday_occurrences[index] else 0.0,
            "turnos": weekday_shift_counts[index],
        }
        for index, count in enumerate(weekday_counts)
    ]
    shift_names = {str(shift["id"]): shift["nome"] for shift in shifts if isinstance(shift["id"], int)}
    return {
        "resumo": result,
        "mensal": monthly_result,
        "dias_semana": weekdays,
        "horas_abertura": [
            {
                "hora": hour,
                "os": count,
                "turnos": [shift_names[shift_id] for shift_id, shift_count in hour_shift_counts[hour].items() if shift_count],
                "contagem_por_turno": hour_shift_counts[hour],
            }
            for hour, count in enumerate(hour_counts)
        ],
        "dias_com_registro": len(registration_days),
    }


def _days_of_year(year: int):
    current_day = date(year, 1, 1)
    end_day = date(year + 1, 1, 1)
    while current_day < end_day:
        yield current_day
        current_day += timedelta(days=1)


def _shift_month_hours(year: int, month: int, shift: dict, config: dict) -> float:
    start_day = date(year, month, 1)
    end_day = date(year, month, monthrange(year, month)[1])
    total_hours = 0.0
    current_day = start_day
    while current_day <= end_day:
        if _shift_interval({"ativo_meses": [month], "turno_meses": [shift["id"]] * month}, current_day, config):
            total_hours += float(shift.get("horas_dia", 0))
        current_day += timedelta(days=1)
    return total_hours


def _shift_duration_hours(start_text: str, end_text: str) -> float:
    start = datetime.strptime(start_text, "%H:%M")
    end = datetime.strptime(end_text, "%H:%M")
    if end <= start:
        end += timedelta(days=1)
    return (end - start).total_seconds() / 3600


def _cycle_comparison(orders: list[dict], config: dict, year: int) -> dict:
    effective_date = config.get("vigencia_novo_ciclo")
    previous_turns = config.get("turnos_ciclo_anterior", [])
    if not effective_date or not previous_turns:
        return {"vigencia": effective_date, "anterior": [], "novo": []}
    cutoff = date.fromisoformat(effective_date)
    previous_orders = [order for order in orders if (_timestamp(order.get("data_abertura"), order.get("hora_abertura")) or datetime.max).date() < cutoff]
    current_orders = [order for order in orders if _year_for(order, "data_abertura") == year and (_timestamp(order.get("data_abertura"), order.get("hora_abertura")) or datetime.min).date() >= cutoff]
    shift_templates = {shift["id"]: shift for shift in config.get("turnos", []) if isinstance(shift["id"], int)}
    old_shift_config = []
    for previous_shift in previous_turns:
        current_shift = shift_templates.get(previous_shift["id"], {})
        old_shift_config.append({
            **current_shift,
            "id": previous_shift["id"],
            "nome": previous_shift["nome"],
            "inicio": previous_shift["inicio"],
            "fim": previous_shift["fim"],
            "horas_dia": _shift_duration_hours(previous_shift["inicio"], previous_shift["fim"]),
        })
    old_config = {**config, "turnos": old_shift_config}
    previous_year = cutoff.year - 1
    previous_summary = _shift_statistics(previous_orders, old_config, previous_year)["resumo"]
    current_summary = _shift_statistics(current_orders, config, year)["resumo"]
    return {
        "vigencia": effective_date,
        "anterior": previous_summary,
        "novo": current_summary,
    }


def _maintainer_statistics(orders: list[dict], preventives: list[dict], config: dict, year: int, month: int | None) -> dict:
    period_start, period_end = _period_bounds(year, month)
    team = config.get("manutentores", [])
    results = []
    heatmap = []
    for worker in team:
        worker_name = _normalized_name(worker.get("nome"))
        work_orders = [order for order in orders if worker_name in _order_maintainers(order)]
        top_waiting = []
        top_execution = []
        orders_by_shift: dict[str, int] = {}
        response_values = []
        execution_values = []
        for order in work_orders:
            opened_at = _timestamp(order.get("data_abertura"), order.get("hora_abertura"))
            all_sessions = order.get("atendimentos") if isinstance(order.get("atendimentos"), list) else []
            for session in _attendance_sessions(order, worker_name):
                session_start = _timestamp(session.get("data_inicio"), session.get("hora_inicio"))
                session_end = _timestamp(session.get("data_fim"), session.get("hora_fim"))
                # After a shift handoff the order waits until the next maintainer takes over.
                previous_ends = [
                    end for other in all_sessions
                    if other is not session
                    and (end := _timestamp(other.get("data_fim"), other.get("hora_fim"))) is not None
                    and session_start is not None and end <= session_start
                ]
                joined_active_service = any(
                    other is not session
                    and (other_start := _timestamp(other.get("data_inicio"), other.get("hora_inicio"))) is not None
                    and session_start is not None and other_start <= session_start
                    and ((other_end := _timestamp(other.get("data_fim"), other.get("hora_fim"))) is None or other_end > session_start)
                    for other in all_sessions
                )
                wait_from = max(previous_ends) if previous_ends and not joined_active_service else opened_at
                response_hours = _hours(wait_from, session_start)
                execution_hours = _hours(session_start, session_end)
                if response_hours is not None and response_hours >= 0:
                    response_values.append(response_hours)
                    top_waiting.append({"os": order.get("id"), "maquina": order.get("maquina"), "prioridade": order.get("prioridade"), "horas": response_hours})
                if execution_hours is not None and execution_hours >= 0:
                    execution_values.append(execution_hours)
                    top_execution.append({"os": order.get("id"), "maquina": order.get("maquina"), "prioridade": order.get("prioridade"), "horas": execution_hours})
                shift_id = session.get("turno_inicio") or _opening_shift({
                    "data_abertura": session.get("data_inicio"),
                    "hora_abertura": session.get("hora_inicio"),
                }, config)
                if shift_id is not None:
                    orders_by_shift[str(shift_id)] = orders_by_shift.get(str(shift_id), 0) + 1
        response_total = sum(response_values)
        execution_total = sum(execution_values)
        by_month_hours = []
        year_start = month or 1
        year_end = month or 12
        for current_month in range(year_start, year_end + 1):
            month_start, month_end = _period_bounds(year, current_month)
            schedule = _work_intervals_for_period(worker, month_start, month_end, config)
            available_hours = _union_hours(schedule)
            work_records = [
                order for order in work_orders
                if any(_month_for(session, "data_inicio") == current_month for session in _attendance_sessions(order, worker_name))
            ]
            preventive_records = [
                item for item in preventives
                if worker_name in {_normalized_name(name) for name in (item.get("executores") or item.get("manutentores") or [])}
                and _month_for(item, "data_inicio") == current_month
            ]
            os_intervals = []
            preventive_intervals = []
            for record in work_records:
                for session in _attendance_sessions(record, worker_name):
                    raw_interval = _attendance_interval(session, month_start, month_end)
                    if raw_interval:
                        os_intervals.extend(_intersections(raw_interval, schedule))
            for record in preventive_records:
                raw_interval = _preventive_interval(record, month_start, month_end)
                if raw_interval:
                    preventive_intervals.extend(_intersections(raw_interval, schedule))
            os_hours = _union_hours(os_intervals)
            occupied_before_deduction = _union_hours(os_intervals + preventive_intervals)
            deductions = sum(float(record.get("desconto_intervalo_horas", 0) or 0) for record in preventive_records)
            preventive_hours = max(0.0, occupied_before_deduction - os_hours - deductions)
            occupied_hours = os_hours + preventive_hours
            by_month_hours.append({
                "mes": current_month,
                "horas_disponiveis": available_hours,
                "horas_os_sem_sobreposicao": os_hours,
                "horas_preventiva_liquida": preventive_hours,
                "horas_ocupadas": occupied_hours,
                "utilizacao": occupied_hours / available_hours if available_hours else None,
            })
        available_hours_total = sum(item["horas_disponiveis"] for item in by_month_hours)
        os_hours_total = sum(item["horas_os_sem_sobreposicao"] for item in by_month_hours)
        preventive_hours_total = sum(item["horas_preventiva_liquida"] for item in by_month_hours)
        occupied_hours_total = sum(item["horas_ocupadas"] for item in by_month_hours)
        results.append({
            "nome": worker.get("nome"),
            "funcao": worker.get("funcao", ""),
            "os": len(work_orders),
            "chegada_media_horas": _average(response_values),
            "atuacao_media_horas": _average(execution_values),
            "aproveitamento_atendimento": execution_total / (response_total + execution_total) if response_total + execution_total else None,
            "os_por_turno": orders_by_shift,
            "top_chegada": sorted(top_waiting, key=lambda item: (-item["horas"], str(item["os"])))[:5],
            "top_atuacao": sorted(top_execution, key=lambda item: (-item["horas"], str(item["os"])))[:5],
            "horas_disponiveis": available_hours_total,
            "horas_os_sem_sobreposicao": os_hours_total,
            "horas_preventiva_liquida": preventive_hours_total,
            "horas_ocupadas": occupied_hours_total,
            "utilizacao": occupied_hours_total / available_hours_total if available_hours_total else None,
            "ociosidade": max(0.0, 1 - occupied_hours_total / available_hours_total) if available_hours_total else None,
            "mensal": by_month_hours,
        })
        heatmap.append({"nome": worker.get("nome"), "utilizacao_mensal": [
            next((item["utilizacao"] for item in by_month_hours if item["mes"] == current_month), None)
            for current_month in range(1, 13)
        ]})
    return {"resumo": results, "heatmap": heatmap}


def _data_quality(orders: list[dict], config: dict) -> list[dict]:
    known_workers = {_normalized_name(worker.get("nome")): worker for worker in config.get("manutentores", [])}
    issues = []
    for order in orders:
        order_id = order.get("id", "OS sem número")
        opened_at = _timestamp(order.get("data_abertura"), order.get("hora_abertura"))
        started_at = _timestamp(order.get("data_inicio"), order.get("hora_inicio"))
        closed_at = _timestamp(order.get("data_fechamento"), order.get("hora_fechamento"))
        maintainers = _order_maintainers(order)
        if not order.get("maquina"):
            issues.append({"os": order_id, "tipo": "Máquina não informada"})
        if not order.get("sintomas"):
            issues.append({"os": order_id, "tipo": "Sintomas não informados"})
        if not maintainers and order.get("status") != "aberta":
            issues.append({"os": order_id, "tipo": "Manutentor não informado"})
        raw_maintainers = order.get("manutentores") or ([order.get("manutentor")] if order.get("manutentor") else [])
        normalized_raw = [_normalized_name(name) for name in raw_maintainers if _normalized_name(name)]
        if len(normalized_raw) != len(set(normalized_raw)):
            issues.append({"os": order_id, "tipo": "Manutentor duplicado na mesma OS"})
        if opened_at is None:
            issues.append({"os": order_id, "tipo": "Data/hora de abertura inválida"})
        if started_at and opened_at and started_at < opened_at:
            issues.append({"os": order_id, "tipo": "Início anterior à abertura"})
        if closed_at and started_at and closed_at < started_at:
            issues.append({"os": order_id, "tipo": "Baixa anterior ao início"})
        response_hours = _hours(opened_at, started_at)
        timeline = order_timeline(order)
        execution_hours = timeline["atuacao_h"] if timeline["encerrada"] else None
        if response_hours is not None and response_hours > config.get("limite_chegada_valida_horas", 240):
            issues.append({"os": order_id, "tipo": "Tempo de chegada acima do limite"})
        if execution_hours is not None and execution_hours > config.get("limite_atuacao_valida_horas", 24):
            issues.append({"os": order_id, "tipo": "Tempo de atuação acima do limite"})
        if order.get("status") == "fechada" and (started_at is None or closed_at is None):
            issues.append({"os": order_id, "tipo": "OS encerrada sem início ou horário de baixa"})
        for worker_name in maintainers:
            worker = known_workers.get(worker_name)
            if worker is None:
                issues.append({"os": order_id, "tipo": f"Manutentor não cadastrado: {worker_name}"})
            elif opened_at and opened_at.month not in worker.get("ativo_meses", []):
                issues.append({"os": order_id, "tipo": f"Manutentor inativo no mês: {worker_name}"})
    return issues


def calculate_kpis(orders: list[dict], preventives: list[dict], config: dict, year: int, month: int | None = None) -> dict:
    opened_in_year = [order for order in orders if _year_for(order, "data_abertura") == year]
    selected_orders = _selected_orders(orders, year, month)
    closed_in_year = _closed_in_period(orders, year, None)
    selected_closures = _closed_in_period(orders, year, month)
    preventives_in_year = [item for item in preventives if _year_for(item, "data_inicio") == year]
    selected_preventives = [item for item in preventives if _year_for(item, "data_inicio") == year and (month is None or _month_for(item, "data_inicio") == month)]
    now = _now()
    selected_timelines = [(order, order_timeline(order, now)) for order in selected_orders]
    closure_timelines = [order_timeline(order, now) for order in selected_closures]
    response_values = [tl["chegada_h"] for _, tl in selected_timelines if _valid(tl["chegada_h"])]
    execution_values = [tl["atuacao_h"] for tl in closure_timelines if _valid(tl["atuacao_h"])]
    handoff_wait_values = [tl["espera_turno_h"] for tl in closure_timelines if _valid(tl["espera_turno_h"])]
    cycle_values = [tl["total_h"] for tl in closure_timelines if _valid(tl["total_h"])]
    machine_stats = _machine_statistics(selected_orders, config, year)
    shift_stats = _shift_statistics(selected_orders, config, year)
    maintainer_stats = _maintainer_statistics(selected_orders, selected_preventives, config, year, month)
    quality_issues = _data_quality(selected_orders, config)
    team_available_hours = sum(worker["horas_disponiveis"] for worker in maintainer_stats["resumo"])
    team_occupied_hours = sum(worker["horas_ocupadas"] for worker in maintainer_stats["resumo"])
    monthly = []
    for current_month in range(1, 13):
        month_orders = _selected_orders(orders, year, current_month)
        month_machine_stats = _machine_statistics(month_orders, config, year)
        month_closed = _closed_in_period(orders, year, current_month)
        month_timelines = [order_timeline(order, now) for order in month_orders]
        month_closed_timelines = [order_timeline(order, now) for order in month_closed]
        composition = _time_composition(month_orders, now)
        monthly.append({
            "mes": current_month,
            "os": len(month_orders),
            "os_parada": sum(1 for order in month_orders if _is_yes(order.get("parada"))),
            "horas_parada": month_machine_stats["horas_parada_total"],
            "horas_parada_indice": month_machine_stats["horas_parada_indice"],
            "horas_disponiveis": monthrange(year, current_month)[1] * 24 if month_orders else 0,
            "indice_parada": month_machine_stats["indice_parada"],
            "encerradas": len(month_closed),
            "meta": config.get("meta_indice_parada", 0.05),
            "chegada_media_horas": _average([tl["chegada_h"] for tl in month_timelines if _valid(tl["chegada_h"])]),
            "atuacao_media_horas": _average([tl["atuacao_h"] for tl in month_closed_timelines if _valid(tl["atuacao_h"])]),
            "espera_turno_media_horas": _average([tl["espera_turno_h"] for tl in month_closed_timelines if _valid(tl["espera_turno_h"])]),
            "tempo_total_medio_horas": _average([tl["total_h"] for tl in month_closed_timelines if _valid(tl["total_h"])]),
            "horas_espera_inicial": composition["espera_inicial"],
            "horas_espera_turno": composition["espera_turno"],
            "horas_atuacao": composition["atuacao"],
        })
    overall_machine_stats = _machine_statistics(opened_in_year, config, year)
    annual_shift_stats = _shift_statistics(opened_in_year, config, year)
    annual_maintainer_stats = _maintainer_statistics(opened_in_year, preventives_in_year, config, year, None)
    annual_quality_issues = _data_quality(opened_in_year, config)
    annual_available_hours = sum(worker["horas_disponiveis"] for worker in annual_maintainer_stats["resumo"])
    annual_occupied_hours = sum(worker["horas_ocupadas"] for worker in annual_maintainer_stats["resumo"])
    longest_waits = []
    for order, timeline in selected_timelines:
        waiting_hours = timeline["chegada_h"] if _valid(timeline["chegada_h"]) else timeline["espera_agora_h"]
        if _valid(waiting_hours):
            longest_waits.append({
                "os": order.get("id"),
                "maquina": order.get("maquina"),
                "prioridade": order.get("prioridade"),
                "horas_espera": waiting_hours,
                "aguardando_agora": timeline["chegada_h"] is None,
                "data_abertura": order.get("data_abertura"),
                "hora_abertura": order.get("hora_abertura"),
            })
    waiting_now = [tl["espera_agora_h"] for tl in (order_timeline(order, now) for order in orders) if tl["espera_agora_h"] is not None]
    daily = []
    if month is not None:
        for day_number in range(1, monthrange(year, month)[1] + 1):
            day_text = date(year, month, day_number).isoformat()
            day_orders = [order for order in selected_orders if str(order.get("data_abertura"))[:10] == day_text]
            daily.append({
                "dia": day_number,
                "abertas": len(day_orders),
                "encerradas": sum(1 for order in selected_closures if str(order.get("data_fechamento"))[:10] == day_text),
                "horas_parada": sum(
                    tl["total_h"] for order in day_orders
                    if _is_yes(order.get("parada")) and _valid((tl := order_timeline(order, now))["total_h"])
                ),
            })
    preventive_months = []
    for current_month in range(1, 13):
        month_items = [item for item in preventives_in_year if _month_for(item, "data_inicio") == current_month]
        preventive_months.append({
            "mes": current_month,
            "quantidade": len(month_items),
            "horas": sum(
                max(0.0, value - float(item.get("desconto_intervalo_horas", 0) or 0))
                for item in month_items
                if (value := _hours(_timestamp(item.get("data_inicio"), item.get("hora_inicio")), _timestamp(item.get("data_fim"), item.get("hora_fim")))) is not None and value > 0
            ),
        })
    quality_by_type: dict[str, int] = {}
    for issue in quality_issues:
        kind = str(issue["tipo"]).split(":")[0]
        quality_by_type[kind] = quality_by_type.get(kind, 0) + 1
    active_maintainers = sum(
        1 for worker in config.get("manutentores", [])
        if month is None and worker.get("ativo_meses")
        or month is not None and month in worker.get("ativo_meses", [])
    )
    recommendations = []
    if machine_stats["indice_parada"] is not None and machine_stats["indice_parada"] > config.get("meta_indice_parada", 0.05):
        recommendations.append("O índice de parada excede a meta definida no arquivo de referência.")
    if machine_stats["ranking"] and machine_stats["ranking"][0]["horas_parada"] > 0:
        top_machine = machine_stats["ranking"][0]
        recommendations.append(f"Priorizar análise de {top_machine['maquina']}, máquina com maior tempo de parada no período.")
    if quality_issues:
        recommendations.append(f"Há {len(quality_issues)} registro(s) com dados a revisar antes de consolidar os indicadores.")
    return {
        "ano": year,
        "mes": month,
        "meta_indice_parada": config.get("meta_indice_parada", 0.05),
        "resumo": {
            "os_no_periodo": len(selected_orders),
            "os_encerradas_no_periodo": len(selected_closures),
            "os_pendentes_agora": sum(1 for order in orders if order.get("status") != "fechada"),
            "os_com_parada": sum(1 for order in selected_orders if _is_yes(order.get("parada"))),
            "horas_parada_total": machine_stats["horas_parada_total"],
            "horas_parada_indice": machine_stats["horas_parada_indice"],
            "horas_disponiveis_indice": machine_stats["horas_disponiveis_indice"],
            "indice_parada": machine_stats["indice_parada"],
            "desvio_meta": machine_stats["indice_parada"] - config.get("meta_indice_parada", 0.05) if machine_stats["indice_parada"] is not None else None,
            "chegada_media_horas": _average(response_values),
            "atuacao_media_horas": _average(execution_values),
            "tempo_total_medio_horas": _average(cycle_values),
            "espera_turno_media_horas": _average(handoff_wait_values),
            "os_em_espera_agora": len(waiting_now),
            "maior_espera_agora_horas": max(waiting_now) if waiting_now else None,
            "atualizado_em": now.isoformat(timespec="seconds"),
            "utilizacao_equipe": team_occupied_hours / team_available_hours if team_available_hours else None,
            "manutentores_ativos": active_maintainers,
            "registros_revisar": len(quality_issues),
            "preventivas_no_periodo": len(selected_preventives),
        },
        "evolucao_mensal": monthly,
        "evolucao_diaria": daily,
        "qualidade_por_tipo": quality_by_type,
        "maquinas": machine_stats,
        "turnos": shift_stats,
        "manutentores": maintainer_stats,
        "qualidade": quality_issues,
        "preventivas": {
            "quantidade": len(selected_preventives),
            "por_mes": preventive_months,
            "horas": sum(
                max(0.0, value - float(item.get("desconto_intervalo_horas", 0) or 0))
                for item in selected_preventives
                if (value := _hours(_timestamp(item.get("data_inicio"), item.get("hora_inicio")), _timestamp(item.get("data_fim"), item.get("hora_fim")))) is not None and value > 0
            ),
        },
        "recomendacoes": recommendations,
        "maiores_esperas": sorted(longest_waits, key=lambda item: (-item["horas_espera"], item["data_abertura"] or ""))[:5],
        "comparativo_ciclos": _cycle_comparison(orders, config, year),
        "ano_completo": {
            "os": len(opened_in_year),
            "encerradas": len(closed_in_year),
            "indice_parada": overall_machine_stats["indice_parada"],
            "utilizacao_equipe": annual_occupied_hours / annual_available_hours if annual_available_hours else None,
            "maquinas": overall_machine_stats,
            "turnos": annual_shift_stats,
            "manutentores": annual_maintainer_stats,
            "qualidade": annual_quality_issues,
        },
    }