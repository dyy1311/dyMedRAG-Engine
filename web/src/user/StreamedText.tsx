import { useEffect, useMemo, useState } from "react";

type Props = { body: string; startedAt?: number; onGrow?: () => void };

/** 只分批绘制已放行的正文。时间从收到回答开始计算，切到后台也不积压队列。 */
export function StreamedText({ body, startedAt, onGrow }: Props) {
  if (startedAt === undefined || window.matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
    return body;
  }
  return <RevealingText key={startedAt} body={body} startedAt={startedAt} onGrow={onGrow} />;
}

function RevealingText({ body, startedAt, onGrow }: Props & { startedAt: number }) {
  const offsets = useMemo(() => {
    const segments = new Intl.Segmenter(undefined, { granularity: "grapheme" }).segment(body);
    return Array.from(segments, (part) => part.index);
  }, [body]);
  const [now, setNow] = useState(() => performance.now());
  const step = Math.max(3, Math.ceil(offsets.length / 100));
  const end = offsets[6 + Math.floor((now - startedAt) / 32) * step];
  const done = end === undefined;

  useEffect(() => {
    if (done) return;
    const id = window.setInterval(() => setNow(performance.now()), 32);
    return () => window.clearInterval(id);
  }, [done]);

  useEffect(() => {
    onGrow?.();
  }, [end, onGrow]);

  return done ? body : <span aria-busy="true" className="border-r-2 border-current">{body.slice(0, end)}</span>;
}
