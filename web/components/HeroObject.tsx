"use client";

import { useEffect, useRef } from "react";

type Dot = {
  x: number;
  onOld: "pass" | "fail" | "newapi";
  onBug: "kill" | "survive" | "skip";
};

// Fixed real-looking pattern: 28 tests of a PR.
// onOld: what happens when the PR's new test runs against the old code.
// onBug: what happens when a planted bug is applied to the changed lines.
const PATTERN: Pick<Dot, "onOld" | "onBug">[] = [
  { onOld: "fail", onBug: "skip" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "newapi", onBug: "skip" },
  { onOld: "fail", onBug: "skip" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "newapi", onBug: "skip" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "fail", onBug: "skip" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "fail", onBug: "skip" },
  { onOld: "pass", onBug: "kill" },
  { onOld: "pass", onBug: "survive" },
  { onOld: "pass", onBug: "kill" },
];

const COLORS = {
  pass: "#5fd08b",
  fail: "#ef6a6a",
  newapi: "#8b8f95",
  kill: "#ef6a6a",
  survive: "#e8b04a",
  idle: "#2a2d30",
  text: "#8b8f95",
  hair: "rgba(236,235,231,0.10)",
  fg: "#ecebe7",
};

export default function HeroObject() {
  const ref = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    let raf = 0;
    let w = 0;
    let h = 0;

    const resize = () => {
      const rect = canvas.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      w = rect.width;
      h = rect.height;
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    };
    resize();
    const ro = new ResizeObserver(resize);
    ro.observe(canvas);

    const start = performance.now();
    const LOOP = 11000;

    const draw = (now: number) => {
      const t = ((now - start) % LOOP) / LOOP; // 0..1
      ctx.clearRect(0, 0, w, h);

      const padX = 6;
      const cols = 8;
      const rows = Math.ceil(PATTERN.length / cols);
      const lanes = [
        { key: "head", label: "RUN ON THE PR", sub: "all green", y: 0.18 },
        { key: "old", label: "RUN ON THE OLD CODE", sub: "does the test feel the change?", y: 0.5 },
        { key: "bug", label: "RUN WITH A PLANTED BUG", sub: "does any test notice?", y: 0.82 },
      ];

      // phase windows
      const phaseOld = t > 0.18 && t < 0.55;
      const phaseBug = t >= 0.55;
      const sweepOld = Math.min(1, Math.max(0, (t - 0.18) / 0.22));
      const sweepBug = Math.min(1, Math.max(0, (t - 0.55) / 0.25));

      const cellW = (w - padX * 2) / cols;
      const cellH = (h / lanes.length) * 0.52;
      const r = Math.max(3, Math.min(6, cellW * 0.16));

      lanes.forEach((lane, li) => {
        const baseY = h * lane.y - cellH * (rows / 2) * 0.9;
        // lane label
        ctx.font = "600 10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
        ctx.fillStyle = COLORS.text;
        ctx.globalAlpha = 0.9;
        ctx.fillText(lane.label, padX + 2, baseY - 26);
        ctx.globalAlpha = 0.55;
        ctx.font = "10px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
        ctx.fillText(lane.sub, padX + 2, baseY - 13);
        ctx.globalAlpha = 1;

        PATTERN.forEach((p, i) => {
          const cx = padX + (i % cols) * cellW + cellW / 2;
          const cy = baseY + Math.floor(i / cols) * cellH * 0.9 + r + 2;
          const order = (i % cols) / cols * 0.6 + Math.floor(i / cols) * 0.15;
          let color: string = COLORS.idle;
          let alpha = 1;
          let ring = false;

          if (lane.key === "head") {
            // everything is green on the PR itself
            color = COLORS.pass;
            alpha = 0.9;
          } else if (lane.key === "old") {
            if (phaseOld && sweepOld > order) {
              if (p.onOld === "fail") color = COLORS.fail;
              else if (p.onOld === "pass") color = COLORS.pass;
              else color = COLORS.newapi;
              alpha = 0.95;
            } else if (!phaseOld && t < 0.18) {
              color = COLORS.idle;
            } else if (phaseOld) {
              color = COLORS.pass;
              alpha = 0.25;
            } else {
              // after the phase: settled result
              color = p.onOld === "fail" ? COLORS.fail : p.onOld === "pass" ? COLORS.pass : COLORS.newapi;
              alpha = p.onOld === "fail" ? 0.35 : 0.6;
            }
          } else {
            if (phaseBug) {
              const reached = sweepBug > order;
              if (reached) {
                if (p.onBug === "kill") color = COLORS.kill;
                else if (p.onBug === "survive") {
                  color = COLORS.survive;
                  ring = true;
                } else color = COLORS.idle;
                alpha = 1;
              } else {
                color = COLORS.idle;
              }
            } else {
              color = COLORS.idle;
            }
          }

          ctx.globalAlpha = alpha;
          ctx.beginPath();
          ctx.arc(cx, cy, r, 0, Math.PI * 2);
          if (ring) {
            ctx.strokeStyle = color;
            ctx.lineWidth = 1.4;
            ctx.stroke();
            const pulse = 0.5 + 0.5 * Math.sin((now - start) / 520 + i);
            ctx.globalAlpha = 0.25 + 0.25 * pulse;
            ctx.fillStyle = color;
            ctx.beginPath();
            ctx.arc(cx, cy, r * 0.55, 0, Math.PI * 2);
            ctx.fill();
          } else if (color === COLORS.idle) {
            ctx.strokeStyle = "rgba(236,235,231,0.14)";
            ctx.lineWidth = 1;
            ctx.stroke();
          } else {
            ctx.fillStyle = color;
            ctx.fill();
          }
          ctx.globalAlpha = 1;
        });

        // hairline under each lane
        const lineY = baseY + rows * cellH * 0.9 + 10;
        ctx.strokeStyle = COLORS.hair;
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(padX, lineY);
        ctx.lineTo(w - padX, lineY);
        ctx.stroke();
      });

      // legend at the bottom
      const ly = h - 8;
      ctx.font = "10.5px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace";
      const items: [string, string][] = [
        [COLORS.fail, "fails without the change"],
        [COLORS.pass, "passes on both: hollow"],
        [COLORS.newapi, "new API only"],
        [COLORS.survive, "planted bug survived"],
      ];
      let x = padX + 2;
      items.forEach(([c, label]) => {
        ctx.fillStyle = c;
        ctx.beginPath();
        ctx.arc(x + 4, ly - 3, 3, 0, Math.PI * 2);
        ctx.fill();
        ctx.fillStyle = COLORS.text;
        ctx.fillText(label, x + 12, ly);
        x += ctx.measureText(label).width + 30;
      });

      raf = requestAnimationFrame(draw);
    };
    raf = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(raf);
      ro.disconnect();
    };
  }, []);

  return (
    <div className="hero-object" aria-hidden="true">
      <canvas ref={ref} />
    </div>
  );
}
