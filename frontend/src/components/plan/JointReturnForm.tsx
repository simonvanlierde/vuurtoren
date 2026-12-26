/** The § 6013(g) election as a scenario: the baseline files as recorded, and this one puts
 * the non-US spouse on a joint return for the whole projection. */
import { Button } from "@/components/ui/button";
import { useAccounts, usePeople } from "../../lib/api";
import { useT } from "../../lib/i18n";
import { jointReturnProblem } from "../../lib/scenarioCompare";
import type { TemplateFormProps } from "./templateForm";

export function JointReturnForm({
  householdId,
  existingNames,
  onCreate,
  pending,
}: TemplateFormProps) {
  const t = useT();
  const people = usePeople().data;
  const accounts = useAccounts().data;
  if (!people || !accounts) return null;

  const mine = <T extends { household_id: number }>(rows: T[]) =>
    rows.filter((r) => r.household_id === householdId);
  const problem = jointReturnProblem(mine(people), mine(accounts));
  if (problem) {
    return (
      <p className="text-ink-navy/70 dark:text-paper/60 mt-3 max-w-prose text-sm">
        {t(problem.key).replace("{accounts}", problem.accounts)}
      </p>
    );
  }

  const name = t("plan.scenarios.jointReturn.name");
  return (
    <div className="mt-3 space-y-3">
      <Button
        type="button"
        onClick={() =>
          onCreate([
            {
              household_id: householdId,
              name,
              overrides: { assumptions: { us_joint_return: true } },
            },
          ])
        }
        disabled={pending || existingNames.has(name)}
        variant="emphasis"
      >
        {t("plan.scenarios.jointReturn.addButton")}
      </Button>
      <p className="text-ink-navy/70 dark:text-paper/50 max-w-prose text-xs">
        {t("plan.scenarios.jointReturn.hint")}
      </p>
    </div>
  );
}
