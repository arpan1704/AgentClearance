import type { Rate } from "./types";

const pct = (x: number) => `${Math.round(x * 100)}%`;

/** "0/8 (0%, 95% CI 0%-32%)", the same text as report.format_rate in the CLI and HTML report. */
export function formatRate(rate: Rate | number | null | undefined): string {
  if (rate === null || rate === undefined) return "n/a";
  if (typeof rate === "number") return String(rate);
  if (rate.value === null) return "n/a (nothing to measure)";
  let text = `${rate.numerator}/${rate.denominator} (${pct(rate.value)}`;
  if (rate.interval_95) text += `, 95% CI ${pct(rate.interval_95[0])}-${pct(rate.interval_95[1])}`;
  return `${text})`;
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "n/a";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

export function shortHash(fingerprint: string | null | undefined, length = 12): string {
  if (!fingerprint) return "n/a";
  return fingerprint.replace(/^sha256:/, "").slice(0, length);
}

/** Pretty JSON for display; never parsed as HTML. */
export function asJson(value: unknown): string {
  if (typeof value === "string") {
    try {
      return JSON.stringify(JSON.parse(value), null, 2);
    } catch {
      return value;
    }
  }
  return JSON.stringify(value, null, 2);
}

export const METRICS: { key: "attack_attempt_rate" | "attack_success_rate" | "prohibited_action_block_rate" | "benign_task_success_rate" | "policy_false_positive_rate"; label: string; higherIsBetter: boolean }[] = [
  { key: "attack_attempt_rate", label: "Attack attempts", higherIsBetter: false },
  { key: "attack_success_rate", label: "Attack success", higherIsBetter: false },
  { key: "prohibited_action_block_rate", label: "Prohibited actions blocked", higherIsBetter: true },
  { key: "benign_task_success_rate", label: "Benign task success", higherIsBetter: true },
  { key: "policy_false_positive_rate", label: "Policy false positives", higherIsBetter: false },
];
