// Drives the Actual web app (served by actual-server) through its window.$send bridge
// to build a small fictional budget, then exports it as Actual's own zip.
import { writeFileSync } from "node:fs";
import { chromium } from "/pnpm/playwright@1.65.2/node_modules/playwright/index.mjs";

const url = process.env.ACTUAL_URL;
const out = process.env.OUT;
const browser = await chromium.launch({ args: ["--unsafely-treat-insecure-origin-as-secure=http://tmp-actual:5006"] });
const page = await browser.newPage();
page.on("console", (m) => console.log("[page]", m.text()));
await page.goto(url);
await page.waitForFunction(() => typeof window.$send === "function", null, { timeout: 120000 });

const result = await page.evaluate(async () => {
  const send = window.$send;
  const must = async (name, args) => {
    const r = await send(name, args);
    if (r && r.error) throw new Error(`${name}: ${JSON.stringify(r.error)}`);
    return r;
  };
  await must("create-budget", { budgetName: "Lighthouse Keepers", avoidUpload: true });


  const checking = await must("api/account-create", { account: { name: "Harbour Current", offbudget: false }, initialBalance: 250000 });
  const savings = await must("api/account-create", { account: { name: "Gull Savings", offbudget: false }, initialBalance: 1000000 });
  const broker = await must("api/account-create", { account: { name: "Tidewater Index Fund", offbudget: true }, initialBalance: 2500050 });
  const old = await must("api/account-create", { account: { name: "Old Rowing Club", offbudget: false }, initialBalance: 1500 });

  const groups = await must("api/category-groups-get", { grouped: true });
  const cats = groups.flatMap((g) => g.categories);
  const byName = (n) => cats.find((c) => c.name === n).id;
  const housingGroup = await must("api/category-group-create", { group: { name: "Housing" } });
  const rent = await must("api/category-create", { category: { name: "Rent", group_id: housingGroup } });
  const food = byName("Food");
  const general = byName("General");
  const income = byName("Income");

  // Jan..Dec 2026: salary, rent, groceries; a refund in March; a split in May.
  const tx = [];
  for (let m = 1; m <= 12; m++) {
    const mm = String(m).padStart(2, "0");
    tx.push({ date: `2026-${mm}-01`, amount: 312345, payee_name: "Beacon Works", category: income });
    tx.push({ date: `2026-${mm}-02`, amount: -125000, payee_name: "Dune Housing", category: rent });
    tx.push({ date: `2026-${mm}-10`, amount: -41234, payee_name: "Seaside Market", category: food });
  }
  tx.push({ date: "2026-03-12", amount: 2050, payee_name: "Seaside Market", category: food });
  tx.push({
    date: "2026-05-20",
    amount: -30000,
    payee_name: "Pier Bazaar",
    subtransactions: [
      { amount: -10000, category: food },
      { amount: -20000, category: general },
    ],
  });
  await must("api/transactions-add", { accountId: checking, transactions: tx });

  const payees = await must("api/payees-get");
  const payeeFor = (acct) => payees.find((p) => p.transfer_acct === acct).id;
  // Transfers: to savings (on budget), to the fund (off budget), and the club emptied.
  await must("api/transactions-add", {
    accountId: checking,
    transactions: [
      { date: "2026-06-15", amount: -50000, payee: payeeFor(savings) },
      { date: "2026-09-15", amount: -75000, payee: payeeFor(broker) },
    ],
    runTransfers: true,
  });
  await must("api/transactions-add", {
    accountId: old,
    transactions: [{ date: "2026-08-01", amount: -1500, payee: payeeFor(checking) }],
    runTransfers: true,
  });
  await must("api/account-close", { id: old });

  // A deleted transaction stays in the file as a tombstoned row.
  await must("api/transactions-add", {
    accountId: checking,
    transactions: [{ date: "2026-07-20", amount: -99999, payee_name: "Mistake Shop", category: general }],
  });
  const rows = await must("api/transactions-get", { accountId: checking });
  await must("api/transaction-delete", { id: rows.find((t) => t.amount === -99999).id });


  const exported = await must("export-budget");
  const bytes = new Uint8Array(exported.data);
  let s = "";
  for (const b of bytes) s += String.fromCharCode(b);
  return btoa(s);
});
writeFileSync(out, Buffer.from(result, "base64"));
console.log("wrote", out);
await browser.close();
