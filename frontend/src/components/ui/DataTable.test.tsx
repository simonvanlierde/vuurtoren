import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import { DataTable } from "./DataTable";

it("leaves a card's label out when its cell renders nothing", () => {
  const html = renderToStaticMarkup(
    <DataTable
      caption="Accounts"
      rows={[
        { id: "a", kind: "Cash" },
        { id: "b", kind: "" },
      ]}
      rowKey={(r) => r.id}
      columns={[
        { header: "Name", title: true, cell: (r) => r.id },
        { header: "Kind", cell: (r) => r.kind !== "" && r.kind },
      ]}
    />,
  );
  // One card label: the skipped row's card shows no empty "Kind".
  expect(html.match(/<dt[^>]*>Kind<\/dt>/g)).toHaveLength(1);
});
