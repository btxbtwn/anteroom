import { CheckCircle2Icon, GaugeIcon, TrendingDownIcon, TrendingUpIcon } from "lucide-react";
import type { CSSProperties } from "react";

import type { GoalPace, GoalPeriod, SellerGoalProgress } from "../api/home";
import { cn } from "../lib/utils";
import { Badge } from "./ui/badge";
import { Tooltip, TooltipPopup, TooltipTrigger } from "./ui/tooltip";

// Pace wording, icons and the gapped pace line follow T3 Code's usage-limit bars
// (https://github.com/pingdotgg/t3code, apps/web/src/components/usage/UsageLimits.tsx).

const PERIOD_NOUN: Record<GoalPeriod, string> = {
  weekly: "week",
  monthly: "month",
  quarterly: "quarter",
  yearly: "year",
};

const PACE: Record<GoalPace, { label: string; icon: typeof GaugeIcon; variant: "success" | "secondary" | "warning" }> = {
  achieved: { label: "Achieved", icon: CheckCircle2Icon, variant: "success" },
  ahead: { label: "Ahead of pace", icon: TrendingUpIcon, variant: "success" },
  on: { label: "On pace", icon: GaugeIcon, variant: "secondary" },
  under: { label: "Under pace", icon: TrendingDownIcon, variant: "warning" },
};

type GoalValueFormatter = (value: number, unit: SellerGoalProgress["unit"]) => string;

/** Sell-through rate is a ratio, not a running total, so it has no pace line. */
export function hasPaceLine(goal: SellerGoalProgress): boolean {
  return goal.metric !== "sell_through_rate";
}

/** What the pace badge means for this goal, in a sentence. */
export function paceDescription(goal: SellerGoalProgress, format: GoalValueFormatter): string {
  const period = PERIOD_NOUN[goal.period];
  if (goal.pace === "achieved") return `Target reached for this ${period}.`;
  if (!hasPaceLine(goal)) {
    if (goal.pace === "under") return `Under target: ${format(goal.remaining, goal.unit)} to go.`;
    return "Close to your target.";
  }
  const paceValue = (goal.target * goal.expected_percent) / 100;
  const gap = format(Math.abs(goal.current - paceValue), goal.unit);
  if (goal.pace === "ahead") return `Ahead of pace: ${gap} past where the pace line is.`;
  if (goal.pace === "under") return `Under pace: ${gap} short of where the pace line is.`;
  return `On pace with the ${period}.`;
}

/** The line under the bar, and what screen readers hear for it. */
export function paceSummary(goal: SellerGoalProgress): string {
  const progress = `${Math.round(goal.progress_percent)}% of target`;
  if (!hasPaceLine(goal)) return progress;
  return `${progress} · ${Math.round(goal.expected_percent)}% of the ${PERIOD_NOUN[goal.period]} gone`;
}

// The tick sits in a transparent gap cut from the bar, clamped so it stays inside at 0% and 100%.
function paceMarkStyles(percent: number): { tick: CSSProperties; gap: CSSProperties } {
  const at = `clamp(3px, ${percent}%, calc(100% - 3px))`;
  const [left, right] = [`calc(${at} - 3px)`, `calc(${at} + 3px)`];
  const [near, far] = ["-1px", "calc(100% + 1px)"];
  return {
    tick: { left: at },
    gap: {
      clipPath: `polygon(${near} ${near}, ${left} ${near}, ${left} ${far}, ${right} ${far}, ${right} ${near}, ${far} ${near}, ${far} ${far}, ${near} ${far})`,
    },
  };
}

export function GoalPaceBadge({ goal, format }: { goal: SellerGoalProgress; format: GoalValueFormatter }) {
  const pace = PACE[goal.pace];
  const Icon = pace.icon;
  const description = paceDescription(goal, format);
  return (
    <Tooltip>
      <TooltipTrigger
        render={<span tabIndex={0} aria-label={description} className="inline-flex rounded-md outline-none focus-visible:ring-2 focus-visible:ring-ring" />}
      >
        <Badge variant={pace.variant} size="sm">
          <Icon aria-hidden />
          {pace.label}
        </Badge>
      </TooltipTrigger>
      <TooltipPopup>
        <span className="flex flex-col gap-0.5">
          <span className="text-foreground">{description}</span>
          {hasPaceLine(goal) && goal.pace !== "achieved" ? (
            <span className="text-muted-foreground">The line is where an even pace would be.</span>
          ) : null}
        </span>
      </TooltipPopup>
    </Tooltip>
  );
}

export function GoalPaceBar({ goal }: { goal: SellerGoalProgress }) {
  const filled = Math.max(0, Math.min(100, goal.progress_percent));
  const mark = hasPaceLine(goal) && goal.pace !== "achieved" ? paceMarkStyles(Math.max(0, Math.min(100, goal.expected_percent))) : null;
  return (
    <div
      className="relative h-3 w-full"
      role="progressbar"
      aria-label={goal.label}
      aria-valuenow={Math.round(filled)}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuetext={paceSummary(goal)}
    >
      <div className="absolute inset-0" style={mark?.gap}>
        <div className="absolute inset-x-0 inset-y-[3px] rounded-full bg-muted" />
        {filled > 0 ? (
          <div
            className={cn(
              "absolute inset-y-[3px] left-0 rounded-full transition-[width]",
              goal.pace === "achieved" ? "bg-success" : "bg-foreground",
            )}
            style={{ width: `${filled}%` }}
          />
        ) : null}
      </div>
      {mark ? (
        <span
          aria-hidden
          data-pace-line=""
          className="absolute inset-y-0 w-0.5 -translate-x-1/2 rounded-full bg-foreground"
          style={mark.tick}
        />
      ) : null}
    </div>
  );
}
