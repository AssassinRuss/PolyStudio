#!/usr/bin/env python3
"""Production State-Delta Doom-Loop Detector (2026 SOTA: OpenCode / OpenHands / DeepEval pattern).

Key design principles to achieve ZERO false positives on useful repeated calls:
  1. Never blocks a repeated tool call blindly on inputs alone — tracks BOTH action AND
     actual observation/output hash (State-Delta). Re-reading a file or re-running
     compare_side_by_side after a render/edit produces a DIFFERENT output hash and resets the streak!
  2. Any mutating tool success (write_file, edit_file, web_download) resets read-loop streaks.
  3. Detects 3 true failure modes:
     - Type A: Stale identical (action + output) repeated >= 3 times with zero state change
     - Type B: Normalized repeated error streak (even with slightly tweaked args) >= 3 times
     - Type C: Period-2 ping-pong cycle (A -> B -> A -> B -> A -> B) with identical outputs
  4. Graduated Escalation Ladder:
     - 1..2: silent (legitimate re-check / flake retry)
     - 3:    soft [LOOP NOTICE] appended to result
     - 4:    strong [LOOP WARNING] appended to result
     - 5+:   [LOOP BREAKER] blocks further redundant output and forces strategy change
"""
from __future__ import annotations

import collections
import hashlib
import json
import re
import time
from typing import Any

_NORM_NUM_RE = re.compile(r"\b(?:0x[0-9a-fA-F]+|\d{2,})\b")
_NORM_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\"<>]+")

MUTATING_TOOLS = {"write_file", "edit_file", "web_download"}


class SmartLoopGuard:
    def __init__(
        self,
        *,
        window: int = 16,
        idle_reset_s: float = 180.0,
        notice_at: int = 3,
        warn_at: int = 4,
        break_at: int = 5,
    ) -> None:
        self.window = window
        self.idle_reset_s = idle_reset_s
        self.notice_at = notice_at
        self.warn_at = warn_at
        self.break_at = break_at
        # Each entry: (ts, tool, action_sig, obs_sig, is_error, norm_err_sig)
        self.trace: collections.deque[tuple[float, str, str, str, bool, str]] = collections.deque(maxlen=window)

    @staticmethod
    def _hash(s: str) -> str:
        return hashlib.sha256(s.encode("utf-8", errors="replace")).hexdigest()[:16]

    def _action_sig(self, tool: str, args: dict[str, Any]) -> str:
        return self._hash(json.dumps({"t": tool, "a": args}, sort_keys=True, ensure_ascii=False))

    def _obs_sig(self, content_blocks: list[dict[str, Any]], is_error: bool) -> str:
        parts: list[str] = ["E" if is_error else "O"]
        for b in content_blocks:
            if not isinstance(b, dict):
                continue
            bt = b.get("type", "")
            if bt == "text":
                # Strip our own loop notices before hashing so notices don't mask identical outputs
                txt = str(b.get("text") or "")
                txt = txt.split("\n\n[LOOP ", 1)[0]
                parts.append("T:" + self._hash(txt))
            elif bt == "image":
                # Hash actual image bytes so updated renders ALWAYS produce a new state hash!
                parts.append("I:" + self._hash(str(b.get("data") or "")))
        return self._hash("|".join(parts))

    def _norm_error_sig(self, tool: str, content_blocks: list[dict[str, Any]]) -> str:
        txt = " ".join(str(b.get("text") or "") for b in content_blocks if isinstance(b, dict) and b.get("type") == "text")
        txt = txt.split("\n\n[LOOP ", 1)[0][:220]
        norm = _NORM_PATH_RE.sub("<PATH>", txt)
        norm = _NORM_NUM_RE.sub("<N>", norm)
        return self._hash(f"{tool}:{norm.lower().strip()}")

    def _maybe_reset_idle(self, now: float) -> None:
        if self.trace and (now - self.trace[-1][0]) > self.idle_reset_s:
            self.trace.clear()

    def observe(
        self,
        tool: str,
        args: dict[str, Any],
        content_blocks: list[dict[str, Any]],
        is_error: bool,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Inspects completed (action, observation) pair. May append a notice/warning or trip breaker."""
        now = time.monotonic()
        self._maybe_reset_idle(now)

        # A successful state-mutating call means forward progress — clear stale read streaks!
        if not is_error and tool in MUTATING_TOOLS:
            self.trace.clear()
            return content_blocks, is_error

        a_sig = self._action_sig(tool, args)
        o_sig = self._obs_sig(content_blocks, is_error)
        e_sig = self._norm_error_sig(tool, content_blocks) if is_error else ""
        self.trace.append((now, tool, a_sig, o_sig, is_error, e_sig))

        # 1. Type A: Consecutive identical (action + observation) streak (zero state change)
        same_ao_streak = 0
        for rec in reversed(self.trace):
            if rec[2] == a_sig and rec[3] == o_sig:
                same_ao_streak += 1
            else:
                break

        # 2. Type B: Consecutive normalized identical error streak (even with tweaked args)
        err_streak = 0
        if is_error:
            for rec in reversed(self.trace):
                if rec[4] and rec[5] == e_sig:
                    err_streak += 1
                else:
                    break

        # 3. Type C: Period-2 ping-pong cycle (A -> B -> A -> B -> A -> B with identical outputs)
        pingpong_cycles = 0
        t_list = list(self.trace)
        if len(t_list) >= 6:
            p1 = (t_list[-2][2], t_list[-2][3])
            p2 = (t_list[-1][2], t_list[-1][3])
            if p1 != p2:
                idx = len(t_list) - 2
                while idx >= 0 and (t_list[idx][2], t_list[idx][3]) == p1 and (t_list[idx + 1][2], t_list[idx + 1][3]) == p2:
                    pingpong_cycles += 1
                    idx -= 2

        severity = max(same_ao_streak, err_streak, pingpong_cycles if pingpong_cycles >= 3 else 0)
        if severity < self.notice_at:
            return content_blocks, is_error

        if pingpong_cycles >= 3:
            reason = f"alternating 2-step cycle repeated {pingpong_cycles} times with identical outputs (zero state change)"
        elif err_streak >= same_ao_streak and is_error:
            reason = f"`{tool}` failed with the same error {err_streak} times consecutively"
        else:
            reason = f"`{tool}` returned the exact same unchanged output {same_ao_streak} times in a row"

        # Escalation Ladder
        if severity >= self.break_at:
            breaker_msg = (
                f"[LOOP BREAKER] Stopped redundant repetition: {reason}. "
                "The environment state has NOT changed. Do NOT repeat this call — pick a completely different strategy or report the blocker to the user."
            )
            return [{"type": "text", "text": breaker_msg}], True

        if severity >= self.warn_at:
            tag = (
                f"\n\n[LOOP WARNING: {reason}. Nothing changed between calls. "
                "One more identical call with unchanged state will trigger a hard block — change approach now.]"
            )
        else:
            tag = (
                f"\n\n[LOOP NOTICE: {reason}. Nothing changed since the previous call — "
                "consider moving forward with the information you already have or trying a different approach.]"
            )

        out = [dict(b) if isinstance(b, dict) else b for b in content_blocks]
        if out and isinstance(out[0], dict) and out[0].get("type") == "text":
            out[0]["text"] = str(out[0].get("text") or "") + tag
        else:
            out.insert(0, {"type": "text", "text": tag.strip()})
        return out, is_error
