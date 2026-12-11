/** Parts the six scenario-template forms share: their props, and labelled controls built
 * on the app's own `Input` and `NativeSelect` so they keep the 44px touch floor. */
import type * as React from "react";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";
import type { ScenarioCreate } from "../../lib/api";
import { NativeSelect } from "../editor/fields";

export interface TemplateFormProps {
  householdId: number;
  existingNames: Set<string>;
  onCreate: (payloads: ScenarioCreate[]) => void;
  pending: boolean;
}

export const LABEL_CLS =
  "text-ink-navy/70 dark:text-paper/60 block text-xs tracking-wide uppercase";

/** The reason a field is refused, under it and wired to it, so a screen reader reads it
 * with the field rather than leaving a disabled button unexplained. */
function invalid(id: string, error?: string) {
  return error ? ({ "aria-invalid": true, "aria-describedby": `${id}-msg` } as const) : {};
}

function FieldError({ id, error }: { id: string; error?: string }) {
  return error ? (
    <p id={`${id}-msg`} className="text-brick mt-1 max-w-64 text-xs">
      {error}
    </p>
  ) : null;
}

export function LabelledInput({
  id,
  label,
  className,
  error,
  ...props
}: { id: string; label: string; error?: string } & React.ComponentProps<"input">) {
  return (
    <div>
      <label htmlFor={id} className={LABEL_CLS}>
        {label}
      </label>
      <Input
        id={id}
        className={cn("mt-1 w-32 tabular-nums", props.type === "month" && "w-auto", className)}
        {...invalid(id, error)}
        {...props}
      />
      <FieldError id={id} error={error} />
    </div>
  );
}

export function LabelledSelect({
  id,
  label,
  error,
  ...props
}: { id: string; label: string; error?: string } & React.ComponentProps<"select">) {
  return (
    <div>
      <label htmlFor={id} className={LABEL_CLS}>
        {label}
      </label>
      <NativeSelect id={id} className="mt-1 w-auto" {...invalid(id, error)} {...props} />
      <FieldError id={id} error={error} />
    </div>
  );
}
