/** A small pie that fills as a project's work is finished. Decorative: pair it with text. */
export function ProgressRing({ value, size = 18 }: { value: number; size?: number }) {
  const share = Math.min(Math.max(value, 0), 1);
  const center = size / 2;
  const radius = center - 1;
  const inner = radius - size * 0.13;
  const angle = share * 2 * Math.PI - Math.PI / 2;
  const x = center + inner * Math.cos(angle);
  const y = center + inner * Math.sin(angle);
  return (
    <svg className="progress-ring" width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
      <circle cx={center} cy={center} r={radius} fill="none" stroke="currentColor" strokeWidth={size * 0.09} />
      {share >= 1 ? (
        <circle cx={center} cy={center} r={inner} fill="currentColor" />
      ) : share > 0 ? (
        <path
          fill="currentColor"
          d={`M ${center} ${center} L ${center} ${center - inner} A ${inner} ${inner} 0 ${share > 0.5 ? 1 : 0} 1 ${x} ${y} Z`}
        />
      ) : null}
    </svg>
  );
}
