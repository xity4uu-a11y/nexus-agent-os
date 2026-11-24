"use client";

import React, { useState } from "react";
import { Check, Copy } from "lucide-react";

export type SemanticTone = "pass" | "warn" | "fail" | "info" | "neutral";

const TONE_MAP: Record<string, SemanticTone> = {
  completed: "pass",
  approved: "pass",
  verified: "pass",
  allow: "pass",
  ok: "pass",
  healthy: "pass",
  passed: "pass",
  pass: "pass",
  env: "pass",

  awaiting_approval: "warn",
  pending: "warn",
  warn: "warn",
  drift_detected: "warn",
  vault: "info",

  failed: "fail",
  rejected: "fail",
  cancelled: "fail",
  block: "fail",
  rug_pull_detected: "fail",
  unsafe_definitions: "fail",
  error: "fail",
  critical: "fail",
  high: "fail",

  running: "info",
  default: "info",

  skipped: "neutral",
  none: "neutral",
  unaudited: "neutral",
  medium: "warn",
  low: "neutral",
};

export function resolveTone(status: string | null | undefined): SemanticTone {
  if (!status) return "neutral";
  return TONE_MAP[status.toLowerCase()] ?? "neutral";
}

export function StatusPill({
  status,
  label,
  tone,
}: {
  status?: string | null;
  label?: string;
  tone?: SemanticTone;
}) {
  const resolved = tone ?? resolveTone(status);
  const text = label ?? (status ? status.replace(/_/g, " ") : "unknown");

  const style: React.CSSProperties = {
    color: `var(--${resolved}-fg)`,
    backgroundColor: `var(--${resolved}-bg)`,
    borderColor: `var(--${resolved}-border)`,
  };

  return (
    <span
      style={style}
      className="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-medium border leading-tight capitalize whitespace-nowrap"
    >
      <span
        className="w-1.5 h-1.5 rounded-full shrink-0"
        style={{ backgroundColor: `var(--${resolved}-fg)` }}
      />
      {text}
    </span>
  );
}

export function CopyButton({
  value,
  label = "Copy",
  className = "",
}: {
  value: string;
  label?: string;
  className?: string;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1600);
    } catch {
      // Fallback ignored if clipboard is unavailable
    }
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      className={`nexus-btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1 text-xs ${className}`}
    >
      {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
      <span>{copied ? "Copied" : label}</span>
    </button>
  );
}

export function ErrorBanner({
  message,
  onDismiss,
}: {
  message: string | null;
  onDismiss?: () => void;
}) {
  if (!message) return null;
  return (
    <div
      style={{
        color: "var(--fail-fg)",
        backgroundColor: "var(--fail-bg)",
        borderColor: "var(--fail-border)",
      }}
      className="border rounded-lg px-3.5 py-2.5 text-xs flex items-start justify-between gap-3"
    >
      <span className="leading-relaxed break-words">{message}</span>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          className="text-xs font-medium underline shrink-0"
        >
          Dismiss
        </button>
      )}
    </div>
  );
}

export function JsonBlock({
  data,
  maxHeight = "max-h-72",
}: {
  data: unknown;
  maxHeight?: string;
}) {
  const formatted =
    typeof data === "string" ? data : JSON.stringify(data ?? {}, null, 2);
  return (
    <pre
      className={`font-mono text-[11px] leading-relaxed bg-elevated border border-hairline rounded-lg p-3 overflow-auto ${maxHeight} text-ink-primary whitespace-pre-wrap break-words`}
    >
      {formatted}
    </pre>
  );
}

export function formatUsd(value: number | null | undefined): string {
  const num = Number(value ?? 0);
  if (num === 0) return "$0.0000";
  if (num < 0.0001) return `$${num.toFixed(6)}`;
  return `$${num.toFixed(4)}`;
}

export function formatMs(value: number | null | undefined): string {
  const num = Number(value ?? 0);
  if (num < 1) return `${num.toFixed(2)} ms`;
  if (num < 1000) return `${num.toFixed(1)} ms`;
  return `${(num / 1000).toFixed(2)} s`;
}

export function formatShortTime(iso: string | null | undefined): string {
  if (!iso) return "--";
  try {
    const dt = new Date(iso);
    return dt.toLocaleString(undefined, {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
    });
  } catch {
    return iso;
  }
}
