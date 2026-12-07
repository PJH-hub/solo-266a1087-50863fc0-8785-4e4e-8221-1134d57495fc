"""TSN 两跳错窗试配引擎（纯 Python，无 Web 依赖，可独立测试）。

模型约定（与页面说明一致）
--------------------------
* 时间单位 us；第二口开窗时刻 ``t2`` 只在整数微秒中选择，且控制窗完整
  落在一个共同周期内：``0 <= t2`` 且 ``t2 + w2_width <= period``。
* 帧串行时长 ``d = 帧长字节 * 8 / 端口速率(Mbps)``（us）。用 Fraction
  精确计算，因此“整微秒边界”判定不会被浮点误差翻转。
* 周期控制帧 CTRL 在周期起点 t=0 即就绪：
  - 第一口控制帧在第一口控制窗起点 ``w1_start`` 开始发送（窗内），
    结束 ``c1_end = w1_start + d1``；必须 ``c1_end <= w1_start + w1_width``。
  - 第一口发全后，经过内置固定转发/传播时延 ``fwd_delay``，第二台交换机
    收全，控制帧在第二口就绪时刻 ``arr2 = c1_end + fwd_delay``。
  - 第二口控制窗为 ``[t2, t2 + w2_width]``；控制帧实际起点
    ``c2_start = max(t2, arr2)``（窗已开但帧未到则等帧；帧在窗内到达
    则到达即发），结束 ``c2_end = c2_start + d2``。
    必须同时满足窗内发完 ``c2_end <= t2 + w2_width`` 与端到端时限
    ``c2_end <= deadline``。
* 普通帧：每口一条确定性内置帧表，FIFO、非抢占；只允许在控制窗之外
  发送。启动一帧前检查它能否在当前可用区间内完整发完；若会越过控制窗
  沿，则不启动（提前停发/保护带），最早改到窗结束时刻之后发送。
  演练范围为一个周期 ``[0, period]``；周期内排不下的普通帧标记
  ``deferred``（顺延下一周期），并给出已等待时间。
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Iterable

from .traffic import (
    BUILTIN_ORDINARY,
    CONTROL_FRAME_BYTES,
    MAX_PERIOD_US,
    NEXT_HOP_DELAY_US,
)

#: 核心判定全部使用 Fraction 精确比较；该常量保留给可能的展示容差。
_EPS = Fraction(1, 10**12)


class ConfigError(ValueError):
    """表单参数不合法。"""

    def __init__(self, message: str, field: str | None = None):
        super().__init__(message)
        self.message = message
        self.field = field


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------


def _as_int(value: Any, name: str, *, minimum: int | None = None,
            maximum: int | None = None) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{name} 必须是整数", name)
    if isinstance(value, int):
        out = value
    elif isinstance(value, float) and value.is_integer():
        out = int(value)
    elif isinstance(value, str) and value.strip() != "":
        try:
            out = int(value.strip())
        except ValueError as exc:
            raise ConfigError(f"{name} 必须是整数微秒", name) from exc
    else:
        raise ConfigError(f"{name} 必须是整数", name)
    if minimum is not None and out < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}", name)
    if maximum is not None and out > maximum:
        raise ConfigError(f"{name} 不能大于 {maximum}", name)
    return out


def _as_fraction(value: Any, name: str, *, positive: bool = False,
                 minimum: Fraction | None = None) -> Fraction:
    if isinstance(value, bool):
        raise ConfigError(f"{name} 必须是数值", name)
    if isinstance(value, (int, float, Fraction)):
        out = Fraction(str(value))
    elif isinstance(value, str) and value.strip():
        try:
            out = Fraction(value.strip())
        except (ValueError, ZeroDivisionError) as exc:
            raise ConfigError(f"{name} 必须是数值", name) from exc
    else:
        raise ConfigError(f"{name} 必须是数值", name)
    if positive and out <= 0:
        raise ConfigError(f"{name} 必须大于 0", name)
    if minimum is not None and out < minimum:
        raise ConfigError(f"{name} 不能小于 {minimum}", name)
    return out


@dataclass(frozen=True)
class TrialConfig:
    rate1: Fraction          # Mbps
    rate2: Fraction          # Mbps
    period: int              # us（整数）
    w1_start: int            # us，第一口控制窗起点
    w1_width: int            # us
    w2_width: int            # us
    deadline: Fraction       # us，自周期起点的端到端时限
    ctrl_len: int = CONTROL_FRAME_BYTES
    fwd_delay: Fraction = NEXT_HOP_DELAY_US

    @property
    def w1_end(self) -> int:
        return self.w1_start + self.w1_width

    @property
    def d_ctrl1(self) -> Fraction:
        return frame_duration_us(self.ctrl_len, self.rate1)

    @property
    def d_ctrl2(self) -> Fraction:
        return frame_duration_us(self.ctrl_len, self.rate2)

    @property
    def ctrl1_end(self) -> Fraction:
        """第一口控制帧发完时刻（从第一口窗起点开始发）。"""
        return Fraction(self.w1_start) + self.d_ctrl1

    @property
    def ctrl2_ready(self) -> Fraction:
        """第二口控制帧收全、可在第二口发送的最早时刻。"""
        return self.ctrl1_end + self.fwd_delay


def parse_config(data: dict[str, Any]) -> TrialConfig:
    """从 JSON / 表单字典解析并校验试配参数。"""
    if not isinstance(data, dict):
        raise ConfigError("请求体必须是参数对象")

    def pick(*keys: str, default: Any = None) -> Any:
        for k in keys:
            if k in data and data[k] is not None and str(data[k]).strip() != "":
                return data[k]
        return default

    rate1 = _as_fraction(pick("rate1_mbps", "rate1", "port1_rate",
                              default=100), "第一口速率", positive=True)
    rate2 = _as_fraction(pick("rate2_mbps", "rate2", "port2_rate",
                              default=100), "第二口速率", positive=True)
    if rate1 > Fraction(10_000_000):
        raise ConfigError("第一口速率超出合理范围（≤ 10 Tbps）", "rate1_mbps")
    if rate2 > Fraction(10_000_000):
        raise ConfigError("第二口速率超出合理范围（≤ 10 Tbps）", "rate2_mbps")

    period = _as_int(pick("period_us", "period", "T", default=1000),
                     "共同周期", minimum=1, maximum=MAX_PERIOD_US)
    w1_start = _as_int(pick("w1_start_us", "w1_start", "first_window_start",
                            default=180),
                       "第一口控制窗起点", minimum=0)
    w1_width = _as_int(pick("w1_width_us", "w1_width", "first_window_width",
                            default=40),
                       "第一口控制窗宽", minimum=1)
    w2_width = _as_int(pick("w2_width_us", "w2_width", "second_window_width",
                            default=60),
                       "第二口控制窗宽", minimum=1)
    deadline = _as_fraction(pick("deadline_us", "deadline", "e2e_deadline",
                                 default=250),
                            "端到端时限", positive=True)
    ctrl_len = _as_int(pick("ctrl_len_bytes", "control_len",
                            default=CONTROL_FRAME_BYTES),
                       "控制帧长度", minimum=1, maximum=65535)
    fwd_delay = _as_fraction(pick("fwd_delay_us", "forward_delay",
                                  default=NEXT_HOP_DELAY_US),
                             "两跳固定转发时延", minimum=Fraction(0))

    if w1_start + w1_width > period:
        raise ConfigError(
            f"第一口控制窗 [{w1_start}, {w1_start + w1_width}] 超出共同周期 "
            f"[0, {period}]：窗起点+窗宽 = {w1_start + w1_width} us",
            "w1_width_us",
        )
    if w2_width > period:
        raise ConfigError(
            f"第二口控制窗宽 {w2_width} us 大于共同周期 {period} us",
            "w2_width_us",
        )
    if deadline > period * 10:
        raise ConfigError("端到端时限过大（超过 10 个周期），请确认单位为 us",
                          "deadline_us")

    return TrialConfig(
        rate1=rate1, rate2=rate2, period=period,
        w1_start=w1_start, w1_width=w1_width, w2_width=w2_width,
        deadline=deadline, ctrl_len=ctrl_len, fwd_delay=fwd_delay,
    )


def frame_duration_us(length_bytes: int, rate_mbps: Fraction) -> Fraction:
    """整帧串行时长（us）：length*8 bit / (rate Mbps)。"""
    return Fraction(length_bytes * 8) / rate_mbps


# ---------------------------------------------------------------------------
# 第二口开窗时刻评估与求解
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Candidate:
    t2: int
    window_start: Fraction
    window_end: Fraction
    ctrl2_start: Fraction
    ctrl2_end: Fraction
    window_slack: Fraction   # 窗尾 - 控制帧发完
    deadline_slack: Fraction  # 时限 - 控制帧发完
    window_ok: bool
    deadline_ok: bool

    @property
    def ok(self) -> bool:
        return self.window_ok and self.deadline_ok


def evaluate_t2(cfg: TrialConfig, t2: int) -> Candidate:
    ws = Fraction(t2)
    we = Fraction(t2 + cfg.w2_width)
    c2_start = max(ws, cfg.ctrl2_ready)
    c2_end = c2_start + cfg.d_ctrl2
    window_slack = we - c2_end
    deadline_slack = cfg.deadline - c2_end
    return Candidate(
        t2=t2, window_start=ws, window_end=we,
        ctrl2_start=c2_start, ctrl2_end=c2_end,
        window_slack=window_slack, deadline_slack=deadline_slack,
        window_ok=c2_end <= we,
        deadline_ok=c2_end <= cfg.deadline,
    )


def _consecutive_ranges(values: Iterable[int]) -> list[list[int]]:
    ranges: list[list[int]] = []
    for v in values:
        if ranges and v == ranges[-1][1] + 1:
            ranges[-1][1] = v
        else:
            ranges.append([v, v])
    return ranges


def _recommend(candidates: list[Candidate]) -> Candidate:
    """推荐“最稳健”的可行整数时刻：最大化两项余量的最小值，平局取最早。"""
    return min(
        candidates,
        key=lambda c: (-min(c.window_slack, c.deadline_slack), c.t2),
    )


def _best_diagnostic_t2(cfg: TrialConfig) -> Candidate:
    """无解时选一次“违规程度最小”的试配时刻（平局取最早），用于定位超时帧。

    先最小化第二口窗超量，再最小化端到端超时量。这样当两口都能在窗内发完、
    只是端到端时限不够时，附带的诊断演练会选一个“两跳均已实发但迟到”的
    时刻，而不是一个连窗都赶不上的时刻，便于页面直接核对实发时序。
    """
    def score(c: Candidate) -> tuple[Fraction, Fraction, int]:
        win_over = max(Fraction(0), c.ctrl2_end - c.window_end)
        dl_over = max(Fraction(0), c.ctrl2_end - cfg.deadline)
        return (win_over, dl_over, c.t2)

    return min((evaluate_t2(cfg, t) for t in _scan_t2(cfg)), key=score)


def _scan_t2(cfg: TrialConfig) -> range:
    return range(0, cfg.period - cfg.w2_width + 1)


# ---------------------------------------------------------------------------
# 普通帧调度（FIFO、非抢占、窗外发送、窗前保护带）
# ---------------------------------------------------------------------------


@dataclass
class OrdinaryJob:
    id: str
    port: int
    arrival: int
    length: int
    tag: str


def builtin_jobs(port: int) -> list[OrdinaryJob]:
    return [
        OrdinaryJob(id=f"O{port}-{idx + 1:02d}", port=port,
                    arrival=arr, length=length, tag=tag)
        for idx, (arr, length, tag) in enumerate(BUILTIN_ORDINARY[port])
    ]


def earliest_feasible_start(s0: Fraction, duration: Fraction,
                            blocks: list[tuple[Fraction, Fraction]],
                            horizon: Fraction) -> Fraction | None:
    """从 ``s0`` 起找最早可完整发送 ``duration`` 的时刻。

    ``blocks`` 是禁止普通帧覆盖的控制窗区间（闭区间语义：帧可在窗沿
    时刻恰好结束/开始，即 ``end == block_start`` 允许）。找不到（超出
    演练 horizon）返回 None。
    """
    s = s0
    while True:
        for b, e in blocks:
            if s + duration <= b:
                # 整帧在本控制窗之前发完。
                return s if s + duration <= horizon else None
            if s < e:
                # 起点落在窗内，或帧会越过窗沿：不可打断，改到窗结束后。
                s = e
                break
        else:
            # 与所有窗均不冲突。
            return s if s + duration <= horizon else None


def schedule_ordinary(jobs: list[OrdinaryJob], window_start: int,
                      window_width: int, rate: Fraction,
                      horizon: int) -> list[dict[str, Any]]:
    """对一个口的内置普通帧做一次确定性调度，返回逐帧结果字典。"""
    jobs = sorted(jobs, key=lambda j: (j.arrival, j.id))
    ws = Fraction(window_start)
    we = Fraction(window_start + window_width)
    blocks = [(ws, we)]
    H = Fraction(horizon)

    results: list[dict[str, Any]] = []
    pending: list[OrdinaryJob] = []
    i = 0
    now = Fraction(0)

    def admit_until(t: Fraction) -> None:
        nonlocal i
        while i < len(jobs) and Fraction(jobs[i].arrival) <= t:
            pending.append(jobs[i])
            i += 1

    while i < len(jobs) or pending:
        admit_until(now)
        if not pending:
            # 队列空：时间跳到下一帧到达。
            now = Fraction(jobs[i].arrival)
            continue

        job = pending[0]
        duration = frame_duration_us(job.length, rate)
        s0 = max(now, Fraction(job.arrival))
        start = earliest_feasible_start(s0, duration, blocks, H)

        if start is None:
            # 队首帧在本周期内找不到不越窗的发送区间；FIFO 下其后所有帧
            # 都只能顺延到下一周期。
            remaining = list(pending) + jobs[i:]
            for rj in remaining:
                results.append(_ordinary_result(
                    rj, None, None, duration if rj is job else
                    frame_duration_us(rj.length, rate),
                    status="deferred",
                    note="本周期内无法在控制窗外完整发送，顺延至下一周期"))
            pending.clear()
            break

        pending.pop(0)
        end = start + duration
        wait = start - Fraction(job.arrival)

        if start >= we:
            if Fraction(job.arrival) < ws and start > Fraction(job.arrival):
                note = "到达时若立即发送会越过控制窗，调度器提前停发，顺延至窗后"
            elif Fraction(job.arrival) >= we:
                note = "控制窗结束后到达/排队，窗外正常发送"
            else:
                note = "控制窗期间排队，窗后发送"
        elif start + duration <= ws:
            if wait > 0:
                note = "在控制窗打开前排队并完整发完"
            else:
                note = "控制窗之前在窗外正常发送"
        else:  # pragma: no cover - 调度器保证不会发生
            note = "窗外发送"

        results.append(_ordinary_result(
            job, start, end, duration, status="sent", wait=wait, note=note))
        now = end

    results.sort(key=lambda r: (r["arrival_us"], r["id"]))
    return results


def _ordinary_result(job: OrdinaryJob, start: Fraction | None,
                    end: Fraction | None, duration: Fraction, *,
                    status: str, note: str,
                    wait: Fraction | None = None) -> dict[str, Any]:
    if status == "sent":
        assert start is not None and end is not None and wait is not None
        return {
            "id": job.id,
            "port": job.port,
            "label": f"{job.id} 普通帧（{job.length} B·{job.tag}）",
            "arrival_us": _num(job.arrival),
            "length_bytes": job.length,
            "duration_us": _num(duration),
            "start_us": _num(start),
            "end_us": _num(end),
            "wait_us": _num(wait),
            "status": "sent",
            "note": note,
        }
    return {
        "id": job.id,
        "port": job.port,
        "label": f"{job.id} 普通帧（{job.length} B·{job.tag}）",
        "arrival_us": _num(job.arrival),
        "length_bytes": job.length,
        "duration_us": _num(duration),
        "start_us": None,
        "end_us": None,
        "wait_us": None,
        "status": "deferred",
        "note": note,
    }


def _num(x: Fraction | int | float) -> float | int:
    if isinstance(x, int):
        return x
    f = Fraction(x)
    # 整微秒值保留 int，其余保留 6 位小数（展示用；判定不走这里）。
    if f.denominator == 1:
        return int(f)
    return round(float(f), 6)


# ---------------------------------------------------------------------------
# 单口演练装配
# ---------------------------------------------------------------------------


def rehearse_port(cfg: TrialConfig, port: int, t2: int) -> dict[str, Any]:
    if port == 1:
        rate = cfg.rate1
        ws, width = cfg.w1_start, cfg.w1_width
        ctrl_start = Fraction(cfg.w1_start)
        ctrl_end = cfg.ctrl1_end
        d_ctrl = cfg.d_ctrl1
        ctrl_id = "CTRL@P1"
        ctrl_name = "周期控制帧·第一口（交换机1 出口）"
        window_label = "第一口控制窗"
        received = True
        # 第一口自身窗内发不完整帧时，按规则不发出。
        sent = ctrl_end <= Fraction(ws + width)
        actual_status = "sent" if sent else "blocked_window"
    else:
        rate = cfg.rate2
        ws, width = t2, cfg.w2_width
        cand = evaluate_t2(cfg, t2)
        ctrl_start = cand.ctrl2_start
        ctrl_end = cand.ctrl2_end
        d_ctrl = cfg.d_ctrl2
        ctrl_id = "CTRL@P2"
        ctrl_name = "周期控制帧·第二口（交换机2 出口）"
        window_label = "第二口控制窗"
        # 第一口未发出 → 第二口根本收不到该控制帧；收到了但赶不上本口
        # 窗尾 → 同样不发出。
        received = cfg.d_ctrl1 <= cfg.w1_width
        sent = received and cand.window_ok
        actual_status = ("not_received" if not received
                         else ("sent" if sent else "blocked_window"))

    ordinary = schedule_ordinary(builtin_jobs(port), ws, width, rate,
                                horizon=cfg.period)
    sent_ordinary = [r for r in ordinary if r["status"] == "sent"]
    # 统计仅用于页面汇总；可行性判定全部基于 Fraction 精确值。
    wait_values = [float(r["wait_us"]) for r in sent_ordinary
                   if r["wait_us"] is not None]
    stats = {
        "total": len(ordinary),
        "sent": len(sent_ordinary),
        "deferred": len(ordinary) - len(sent_ordinary),
        "max_wait_us": round(max(wait_values), 6) if wait_values else 0,
        "avg_wait_us": round(sum(wait_values) / len(wait_values), 6)
        if wait_values else 0,
        "total_wait_us": round(sum(wait_values), 6),
    }

    actual_start = ctrl_start if sent else None
    actual_end = ctrl_end if sent else None
    control = {
        "id": ctrl_id,
        "name": ctrl_name,
        "length_bytes": cfg.ctrl_len,
        "rate_mbps": _num(rate),
        "duration_us": _num(d_ctrl),
        "window_start_us": ws,
        "window_end_us": ws + width,
        "window_width_us": width,
        # 试算字段（沿用原含义）：模型求得的发送起止，即使超窗也保留。
        "tx_start_us": _num(ctrl_start),
        "tx_end_us": _num(ctrl_end),
        "window_slack_us": _num(Fraction(ws + width) - ctrl_end),
        "fits_window": ctrl_end <= Fraction(ws + width),
        # 实发字段：赶不上窗尾/未收到时没有实际发送区间。
        "status": actual_status,
        "received": received,
        "sent": sent,
        "actual_tx_start_us": _num(actual_start) if actual_start is not None else None,
        "actual_tx_end_us": _num(actual_end) if actual_end is not None else None,
        "deadline_exceeded": bool(sent and ctrl_end > cfg.deadline),
        "window_miss_us": _num(max(Fraction(0), ctrl_end - Fraction(ws + width))),
    }

    # 统一时间轴片段（供前端甘特图），按开始时间排序。
    # 控制帧只在真正发出时绘制实发条；未发出/未收到由控制字段说明。
    segments: list[dict[str, Any]] = [
        {"kind": "window", "start_us": ws, "end_us": ws + width,
         "label": window_label},
    ]
    if sent:
        segments.append({
            "kind": "control", "start_us": _num(actual_start),
            "end_us": _num(actual_end),
            **{k: control[k] for k in (
                "id", "name", "tx_start_us", "tx_end_us", "duration_us",
                "fits_window")}},
        )
    for r in ordinary:
        if r["status"] == "sent":
            segments.append({
                "kind": "ordinary", "id": r["id"], "label": r["label"],
                "start_us": r["start_us"], "end_us": r["end_us"],
                "duration_us": r["duration_us"], "arrival_us": r["arrival_us"],
                "wait_us": r["wait_us"],
            })
    segments.sort(key=lambda s: (s["start_us"] if s["start_us"] is not None
                                 else 10**18))

    return {
        "port": port,
        "port_label": f"第{('一' if port == 1 else '二')}口",
        "rate_mbps": _num(rate),
        "window": {"start_us": ws, "end_us": ws + width, "width_us": width},
        "control": control,
        "ordinary": ordinary,
        "ordinary_stats": stats,
        "segments": segments,
    }


# ---------------------------------------------------------------------------
# 失败诊断
# ---------------------------------------------------------------------------


def diagnose_failure(cfg: TrialConfig, t2_trial: int | None = None
                     ) -> dict[str, Any]:
    """构造“一次试配中超时的控制帧”诊断。

    优先报告根因：第一口窗宽不足以发完控制帧；否则选一次违规最小的 t2 试配，
    报告第二口控制帧相对窗尾/时限的超时量。试算字段（trial_t2_us、
    actual_start_us、actual_end_us 等）沿用原含义（模型求得的发送起止），
    另用 sent/hop1_sent/hop2_received/hop2_sent 与 *_sent_* 字段说明实发情况。
    """
    # 1) 第一口自身窗宽不足 —— 任何 t2 都无解，根因在第一跳。
    if cfg.d_ctrl1 > cfg.w1_width:
        t_diag = t2_trial if t2_trial is not None else _best_diagnostic_t2(cfg).t2
        c1_end = cfg.ctrl1_end
        over = cfg.d_ctrl1 - cfg.w1_width
        return {
            "frame_id": "CTRL@P1",
            "frame_name": "周期控制帧（第一口 / 第一台交换机出口）",
            "hop": 1,
            "timeout_kind": "control_window",
            "trial_t2_us": t_diag,
            "detail": (
                f"第一口控制帧 {cfg.ctrl_len} B 在 {_num(cfg.rate1)} Mbps 下"
                f"串行需要 {_num(cfg.d_ctrl1)} us，而第一口控制窗宽只有 "
                f"{cfg.w1_width} us；即使从窗起点 {cfg.w1_start} us 立即发送，"
                f"也要到 {_num(c1_end)} us 才发完，超出窗尾 "
                f"{cfg.w1_end} us 共 {_num(over)} us。"
                "按规则第一口本口控制帧不发出，第二口也就收不到该帧，"
                "第二口开窗时刻无法补救第一跳。"
            ),
            "limit_name": "第一口控制窗尾",
            "limit_us": cfg.w1_end,
            "actual_end_us": _num(c1_end),
            "overrun_us": _num(over),
            "reasons": ["第一口控制窗内无法发完整帧"],
            "suggestion": "加大第一口控制窗宽，或提高第一口速率 / 减小控制帧长。",
            "sent": False,
            "hop1_sent": False,
            "hop2_received": False,
            "hop2_sent": False,
            "send_status": "hop1_blocked",
            "actual_tx_start_us": None,
            "actual_tx_end_us": None,
        }

    # 2) 第一跳 OK，问题在第二口：取违规最小的一次整数试配。
    cand = evaluate_t2(cfg, t2_trial) if t2_trial is not None \
        else _best_diagnostic_t2(cfg)
    win_over = max(Fraction(0), cand.ctrl2_end - cand.window_end)
    dl_over = max(Fraction(0), cand.ctrl2_end - cfg.deadline)
    hop2_sent = cand.window_ok
    reasons: list[str] = []
    if win_over > 0:
        reasons.append("第二口控制帧赶不上本口窗尾，未发出")
    if hop2_sent and dl_over > 0:
        reasons.append("两口均已在各自窗内发完，但超过端到端时限")
    if not reasons:
        reasons = ["该时刻本身满足约束（请改用求解结果）"]

    if win_over > 0:
        timeout_kind = ("control_window_or_deadline" if dl_over > 0
                        else "control_window")
        limit_name = "第二口窗尾"
        parts = [
            f"在试配的第二口开窗时刻 t2={cand.t2} us（窗 "
            f"[{_num(cand.window_start)}, {_num(cand.window_end)}] us）下，"
            f"第一口控制帧已于 {_num(cfg.ctrl1_end)} us 发全（加转发时延 "
            f"{_num(cfg.fwd_delay)} us，第二口 {_num(cfg.ctrl2_ready)} us "
            f"就绪）；第二口控制帧最早 {_num(cand.ctrl2_start)} us 可发，"
            f"若照试算发出，要到 {_num(cand.ctrl2_end)} us 才发完"
            f"（串行 {_num(cfg.d_ctrl2)} us）。"
            f"相对第二口窗尾 {_num(cand.window_end)} us 超出 "
            f"{_num(win_over)} us，按“赶不上本口窗尾就不发”的规则，"
            "第二口本次未发出该控制帧。"
        ]
        if dl_over > 0:
            parts.append(f"该试算时刻同时相对端到端时限 "
                         f"{_num(cfg.deadline)} us 超出 {_num(dl_over)} us。")
    else:
        timeout_kind = "deadline"
        limit_name = "端到端时限"
        parts = [
            f"在试配的第二口开窗时刻 t2={cand.t2} us（窗 "
            f"[{_num(cand.window_start)}, {_num(cand.window_end)}] us）下，"
            f"第一口控制帧于 {_num(cand.ctrl2_start - cfg.fwd_delay)} us 发完，"
            f"第二口控制帧于 {_num(cand.ctrl2_start)} us 开始、"
            f"{_num(cand.ctrl2_end)} us 发完；两口均赶在各自窗尾内发完。"
            f"但相对端到端时限 {_num(cfg.deadline)} us 仍超时 "
            f"{_num(dl_over)} us。"
        ]

    suggestions: list[str] = []
    if cfg.d_ctrl2 > cfg.w2_width:
        suggestions.append(
            f"第二口窗宽 {cfg.w2_width} us 小于控制帧串行时长 "
            f"{_num(cfg.d_ctrl2)} us，至少把窗宽加到 "
            f"{_num(cfg.d_ctrl2)} us 以上")
    if dl_over > 0 and cfg.ctrl2_ready + cfg.d_ctrl2 > cfg.deadline:
        suggestions.append(
            f"即使第二口窗尽早开，控制帧最早也要 "
            f"{_num(cfg.ctrl2_ready + cfg.d_ctrl2)} us 才发完，已晚于时限 "
            f"{_num(cfg.deadline)} us：应放宽时限、提高两口速率、"
            f"减小控制帧长或缩短第一口窗起点/窗宽")
    if win_over > 0 and cfg.d_ctrl2 <= cfg.w2_width:
        suggestions.append("尝试把第二口开窗时刻后移，使控制帧到达时窗已开足")
    if hop2_sent and dl_over > 0 and cfg.ctrl2_ready + cfg.d_ctrl2 <= cfg.deadline:
        suggestions.append(
            f"该时刻两跳都已在窗内发完，只是迟到：把第二口开窗时刻前移"
            f"（越早开窗，控制帧越早发完；最早可于 "
            f"{_num(cfg.ctrl2_ready)} us 就绪，"
            f"{_num(cfg.ctrl2_ready + cfg.d_ctrl2)} us 发完）")

    return {
        "frame_id": "CTRL@P2",
        "frame_name": "周期控制帧（第二口 / 第二台交换机出口）",
        "hop": 2,
        "timeout_kind": timeout_kind,
        "trial_t2_us": cand.t2,
        "detail": "".join(parts),
        "limit_name": limit_name,
        "window_end_us": _num(cand.window_end),
        "deadline_us": _num(cfg.deadline),
        "actual_start_us": _num(cand.ctrl2_start),
        "actual_end_us": _num(cand.ctrl2_end),
        "window_overrun_us": _num(win_over),
        "deadline_overrun_us": _num(dl_over),
        "overrun_us": _num(max(win_over, dl_over)),
        "reasons": reasons,
        "suggestion": "；".join(suggestions) or "调整窗宽、速率或时限后重新试配。",
        "sent": hop2_sent,
        "hop1_sent": True,
        "hop2_received": True,
        "hop2_sent": hop2_sent,
        "send_status": "sent" if hop2_sent else "blocked_window",
        # 实发区间：赶不上窗尾时不发出，故为 None。
        "actual_tx_start_us": _num(cand.ctrl2_start) if hop2_sent else None,
        "actual_tx_end_us": _num(cand.ctrl2_end) if hop2_sent else None,
    }


# ---------------------------------------------------------------------------
# 完整求解 / 单次演练
# ---------------------------------------------------------------------------


def _chain_summary(cfg: TrialConfig, cand: Candidate) -> dict[str, Any]:
    hop1_sent = cfg.d_ctrl1 <= cfg.w1_width
    hop2_received = hop1_sent
    hop2_sent = hop2_received and cand.window_ok
    if not hop1_sent:
        fail_mode = "hop1_blocked"
    elif not hop2_sent:
        fail_mode = "hop2_blocked"
    elif cand.deadline_ok:
        fail_mode = "ok"
    else:
        fail_mode = "late"
    return {
        "period_us": cfg.period,
        "hop1": {
            "port": 1,
            "rate_mbps": _num(cfg.rate1),
            "window_start_us": cfg.w1_start,
            "window_end_us": cfg.w1_end,
            "control_tx_start_us": _num(Fraction(cfg.w1_start)),
            "control_tx_end_us": _num(cfg.ctrl1_end),
            "control_duration_us": _num(cfg.d_ctrl1),
            "window_slack_us": _num(Fraction(cfg.w1_width) - cfg.d_ctrl1),
            "fits_window": cfg.d_ctrl1 <= cfg.w1_width,
            "sent": hop1_sent,
            "actual_tx_start_us": cfg.w1_start if hop1_sent else None,
            "actual_tx_end_us": _num(cfg.ctrl1_end) if hop1_sent else None,
        },
        "between_hops": {
            "store_forward": "第一口控制帧发全后下一跳才开始",
            "fwd_delay_us": _num(cfg.fwd_delay),
            "port2_ready_us": _num(cfg.ctrl2_ready),
            "received": hop2_received,
        },
        "hop2": {
            "port": 2,
            "rate_mbps": _num(cfg.rate2),
            "window_start_us": cand.t2,
            "window_end_us": _num(cand.window_end),
            "window_width_us": cfg.w2_width,
            "control_tx_start_us": _num(cand.ctrl2_start),
            "control_tx_end_us": _num(cand.ctrl2_end),
            "control_duration_us": _num(cfg.d_ctrl2),
            "window_slack_us": _num(cand.window_slack),
            "deadline_us": _num(cfg.deadline),
            "deadline_slack_us": _num(cand.deadline_slack),
            "fits_window": cand.window_ok,
            "meets_deadline": cand.deadline_ok,
            "received": hop2_received,
            "sent": hop2_sent,
            "actual_tx_start_us": _num(cand.ctrl2_start) if hop2_sent else None,
            "actual_tx_end_us": _num(cand.ctrl2_end) if hop2_sent else None,
        },
        # 试算的端到端完成时刻（沿用原含义：模型求得的发完时刻，不论是否实发）。
        "e2e_completion_us": _num(cand.ctrl2_end),
        "e2e_deadline_us": _num(cfg.deadline),
        "e2e_slack_us": _num(cand.deadline_slack),
        # 实发视角：只有两跳都真正发出才有实际完成时刻。
        "ctrl_sent": hop1_sent and hop2_sent,
        "hop1_sent": hop1_sent,
        "hop2_received": hop2_received,
        "hop2_sent": hop2_sent,
        "actual_completion_us": _num(cand.ctrl2_end) if hop2_sent else None,
        "fail_mode": fail_mode,
    }


def simulate(cfg: TrialConfig, t2: int) -> dict[str, Any]:
    """对指定整数 t2 做一次完整两跳演练（无论是否可行都返回时序与诊断）。"""
    if t2 < 0 or t2 + cfg.w2_width > cfg.period:
        raise ConfigError(
            f"第二口开窗时刻 t2={t2} 不合法：需为整数且 "
            f"0 <= t2 <= {cfg.period - cfg.w2_width}", "t2_us")

    cand = evaluate_t2(cfg, t2)
    port1 = rehearse_port(cfg, 1, t2)
    port2 = rehearse_port(cfg, 2, t2)
    chain = _chain_summary(cfg, cand)

    checks = {
        "hop1_window_fit": cfg.d_ctrl1 <= cfg.w1_width,
        "hop2_window_fit": cand.window_ok,
        "e2e_deadline_met": cand.deadline_ok,
        "store_forward_respected": cand.ctrl2_start >= cfg.ctrl1_end,
    }
    feasible = all(checks.values())

    failure = None
    if not feasible:
        failure = diagnose_failure(cfg, t2_trial=t2)

    return {
        "feasible": feasible,
        "t2_us": t2,
        "checks": checks,
        "chain": chain,
        "ports": [port1, port2],
        "failure": failure,
    }


def solve(cfg: TrialConfig) -> dict[str, Any]:
    """扫描全部整数 t2，给出可行开窗时刻集合、区间、推荐值与推荐演练。"""
    candidates = [evaluate_t2(cfg, t) for t in _scan_t2(cfg)]
    hop1_ok = cfg.d_ctrl1 <= cfg.w1_width

    # 整链可行 = 第一跳窗约束 + 第二口每个候选时刻的窗/时限约束。
    if hop1_ok:
        feasible_cands = [c for c in candidates if c.ok]
        feasible_t2 = [c.t2 for c in feasible_cands]
        ranges = _consecutive_ranges(feasible_t2)
    else:
        feasible_cands = []
        feasible_t2 = []
        ranges = []

    result: dict[str, Any] = {
        "config": _config_json(cfg),
        "scan": {
            "t2_min": 0,
            "t2_max": cfg.period - cfg.w2_width,
            "integer_step_us": 1,
            "candidates_scanned": len(candidates),
        },
        "hop1_window_ok": hop1_ok,
        "feasible_count": len(feasible_t2),
        "feasible_ranges": ranges,
        "feasible_opens": feasible_t2[:2000],
        "opens_truncated": len(feasible_t2) > 2000,
        "recommended_t2_us": None,
        "rehearsal": None,
        "failure": None,
        "messages": [],
    }

    result["messages"].append(
        f"第一口控制窗 [{cfg.w1_start}, {cfg.w1_end}] us，控制帧串行 "
        f"{_num(cfg.d_ctrl1)} us，"
        + ("可在窗内完整发送。" if hop1_ok
           else f"超出窗宽 {_num(cfg.d_ctrl1 - cfg.w1_width)} us，第一跳无解。"))

    if not hop1_ok or not feasible_cands:
        result["failure"] = diagnose_failure(cfg)
        result["messages"].append(
            "未找到满足全部约束的整数开窗时刻；已给出一次违规最小试配中"
            "超时的控制帧。")
        # 即便无解，也附一次诊断试配的完整时序，便于页面核对。
        diag_t2 = result["failure"]["trial_t2_us"]
        result["rehearsal"] = simulate(cfg, diag_t2)
        return result

    rec = _recommend(feasible_cands)
    result["recommended_t2_us"] = rec.t2
    result["messages"].append(
        f"在 {result['scan']['t2_min']}..{result['scan']['t2_max']} us 中"
        f"共 {len(feasible_t2)} 个整微秒开窗时刻可行，连续区间 "
        + "、".join(f"[{a}, {b}]" for a, b in ranges)
        + f"；推荐 t2={rec.t2} us（窗 "
        f"[{rec.t2}, {rec.t2 + cfg.w2_width}]，综合窗余量 "
        f"{_num(min(rec.window_slack, rec.deadline_slack))} us 最大）。")
    result["rehearsal"] = simulate(cfg, rec.t2)
    return result


def _config_json(cfg: TrialConfig) -> dict[str, Any]:
    return {
        "rate1_mbps": _num(cfg.rate1),
        "rate2_mbps": _num(cfg.rate2),
        "period_us": cfg.period,
        "w1_start_us": cfg.w1_start,
        "w1_width_us": cfg.w1_width,
        "w2_width_us": cfg.w2_width,
        "deadline_us": _num(cfg.deadline),
        "ctrl_len_bytes": cfg.ctrl_len,
        "fwd_delay_us": _num(cfg.fwd_delay),
    }
