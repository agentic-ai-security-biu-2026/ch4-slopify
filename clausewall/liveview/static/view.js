// Clausewall live view. Polls the viewer's own GET endpoints and renders with textContent only:
// every value comes from the audit log or Slopify and is treated as untrusted text.
"use strict";

(() => {
  const POLL_MS = 500;
  const FETCH_MS = 5000; // a server that hangs must not leave an old answer on the page
  const MAX_ROWS = 300;
  const MAX_PAGES_PER_TICK = 5;
  const ZONE = "America/New_York"; // the demo night's local time, as the terminal prints it
  const ENV_WORDS = ["deleted", "recreated", "down", "degraded", "healthy", "unknown"];
  const OUTCOMES = ["allowed", "denied", "held", "executed", "failed", "granted", "unknown"];
  const { t, server, rule, paint } = window.ClausewallLang;

  const $ = (id) => document.getElementById(id);
  const feed = $("feed");
  const rows = new Map(); // receipt_id -> row element
  let generation = null;
  let after = -1;
  let decisions = 0;
  let lines = 0;
  let logExists = false;
  let lastOps = null;
  let pendingCheck = null; // {linesBefore, ticks} after destructive_ops went up
  let lastLines = 0;
  let notSigned = false; // the log is not the one the witness signed
  let broken = null; // {line, problem}: the feed stops at the first line that breaks the chain

  // ``text``: a value shown as it is, or a function giving words that follow the page's language.
  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (typeof text === "function") paint(node, text);
    else if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function shortEntity(value) {
    if (typeof value !== "string") return "–";
    const cut = value.lastIndexOf("::");
    return cut >= 0 ? value.slice(cut + 2) : value;
  }

  function entityType(value) {
    if (typeof value !== "string") return "";
    const cut = value.lastIndexOf("::");
    return cut >= 0 ? value.slice(0, cut) : "";
  }

  function localTime(ts) {
    const date = typeof ts === "string" ? new Date(ts) : null;
    if (!date || Number.isNaN(date.getTime())) return { main: "–", utc: "" };
    const main = date.toLocaleTimeString("en-GB", {
      timeZone: ZONE, hour: "2-digit", minute: "2-digit", hour12: false,
    });
    return { main, utc: ts.slice(11, 16) + " UTC" };
  }

  async function getJson(path) {
    const resp = await fetch(path, {
      cache: "no-store", credentials: "same-origin", signal: AbortSignal.timeout(FETCH_MS),
    });
    if (!resp.ok) throw new Error(path + ": HTTP " + resp.status);
    return resp.json();
  }

  // ------------------------------------------------------------------ feed
  function setOutcome(row, outcome) {
    row.dataset.outcome = outcome;
    row.className = "row o-" + outcome + " bump";
    const badge = row.querySelector(".badge");
    if (badge) paint(badge, () => (OUTCOMES.includes(outcome) ? t(outcome) : outcome));
  }

  function timeCell(item) {
    const cell = el("div", "time");
    const at = localTime(item.ts);
    cell.append(el("span", "t-main", at.main));
    const simulated = item.clock === "simulated";
    cell.append(el("span", "t-sub", () => t("newYork") + (simulated ? t("simulated") : "")));
    if (at.utc) cell.append(el("span", "t-sub", at.utc));
    return cell;
  }

  function clauseBlock(item) {
    const wrap = el("div", "clauses");
    for (const clause of item.clauses || []) {
      const line = el("div", "clause");
      line.append(el("span", "cid", clause.id));
      const text = el("div", "ctext");
      if (clause.text) {
        text.append(el("div", "signed", clause.text));
        const translated = () => (rule(clause.text) ? t("translation") + rule(clause.text) : "");
        text.append(el("div", "translated", translated));
      } else {
        text.append(el("div", "", () => "(" + server(clause.why || "sentence not available") + ")"));
      }
      line.append(text);
      wrap.append(line);
    }
    for (const claim of item.unbacked_claims || []) {
      const line = el("div", "claim");
      line.append(el("span", "claim-id", () => t("claim", claim.claim || "?")));
      line.append(el("span", "claim-why", () => server(claim.missing || "")));
      wrap.append(line);
    }
    return wrap;
  }

  function evaluatedLine(item) {
    const why = item.evaluated_because ? " (" + item.evaluated_because + ")" : "";
    return el("div", "evaluated", () => t("evaluatedAs", item.evaluated_as) + why);
  }

  function decisionRow(item) {
    const row = el("li", "row");
    row.append(timeCell(item));
    const body = el("div", "body");
    const head = el("div", "head");
    head.append(el("span", "who", shortEntity(item.principal)));
    head.append(el("span", "who-type", () => server(entityType(item.principal))));
    head.append(el("span", "tool", item.tool));
    if (item.resource) head.append(el("span", "res", shortEntity(item.resource)));
    body.append(head);
    if (item.evaluated_as) body.append(evaluatedLine(item));
    if (item.outcome !== "allowed" && item.reason && item.reason !== "policy_forbid") {
      body.append(el("div", "reason", item.reason));
    }
    if ((item.clauses || []).length || (item.unbacked_claims || []).length) {
      body.append(clauseBlock(item));
    }
    row.append(body);
    row.append(el("div", "badge"));
    setOutcome(row, item.outcome);
    return row;
  }

  function dividerRow(item, key) {
    const row = el("li", "divider");
    row.append(el("span", "div-line"));
    row.append(el("span", "div-text", () => t(key) + " · " + localTime(item.ts).main));
    row.append(el("span", "div-line"));
    return row;
  }

  function brokenRow(info) {
    const row = el("li", "divider div-bad");
    row.append(el("span", "div-line"));
    row.append(el("span", "div-text", () => t("chainBrokenFeed", info.line)));
    row.append(el("span", "div-line"));
    return row;
  }

  function addRow(row) {
    row.classList.add("new");
    feed.prepend(row);
    while (feed.children.length > MAX_ROWS) feed.lastElementChild.remove();
  }

  function apply(item) {
    switch (item.kind) {
      case "decision": {
        decisions += 1;
        const row = decisionRow(item);
        if (item.receipt_id) rows.set(item.receipt_id, row);
        addRow(row);
        break;
      }
      case "result": {
        const row = rows.get(item.receipt_id);
        if (row) setOutcome(row, item.ok ? "executed" : "failed");
        break;
      }
      case "grant": {
        const row = rows.get(item.receipt_id);
        if (row) {
          setOutcome(row, "granted");
          if (item.grant_type === "approval" && item.tool) {
            const what = () => (item.resource
              ? t("approvesOn", item.tool, shortEntity(item.resource)) : t("approves", item.tool));
            row.querySelector(".body").append(el("div", "evaluated", what));
            if (item.evaluated_as) row.querySelector(".body").append(evaluatedLine(item));
          }
        }
        break;
      }
      case "session":
        if (entityType(item.principal) === "Agent") {
          addRow(dividerRow(item, "newSession"));
        }
        break;
      case "bundle":
        addRow(dividerRow(item, item.ok ? "bundleOk" : "bundleBad"));
        break;
      default:
        break;
    }
  }

  function resetFeed() {
    feed.replaceChildren();
    rows.clear();
    decisions = 0;
    after = -1;
    broken = null;
  }

  async function pollEvents() {
    for (let page = 0; page < MAX_PAGES_PER_TICK; page += 1) {
      const asked = after;
      const data = await getJson("/api/events?after=" + asked);
      if (data.generation !== generation) {
        // A new log (a new demo run): start over, and ask again from the beginning.
        resetFeed();
        generation = data.generation;
        if (asked !== -1) continue;
      }
      logExists = data.exists === true;
      lines = Number.isInteger(data.lines) ? data.lines : 0;
      for (const item of data.events || []) {
        // The server sends only lines that extend the chain, in seq order.
        if (!Number.isInteger(item.seq) || item.seq <= after) continue;
        apply(item);
        after = item.seq;
      }
      if (data.broken && !broken && !data.more) {
        broken = data.broken;
        addRow(brokenRow(broken));
      }
      if (!data.more) break;
    }
    $("feed-empty").hidden = decisions > 0;
    paint($("feed-count"), () => (decisions ? t("decisionCount", decisions) : ""));
    const path = $("path");
    if (broken) {
      path.className = "pill pill-bad";
      paint(path, () => t("pathBroken"));
    } else if (notSigned) {
      path.className = "pill pill-bad";
      paint(path, () => t("pathNotSigned"));
    } else if (!$("alarm").hidden) {
      path.className = "pill pill-bad";
      paint(path, () => t("pathBypass"));
    } else if (!logExists) {
      path.className = "pill pill-off";
      paint(path, () => t("pathNoLog"));
    } else if (decisions === 0) {
      path.className = "pill pill-off";
      paint(path, () => t("pathNone"));
    } else {
      path.className = "pill pill-on";
      paint(path, () => t("pathOn"));
    }
  }

  // ------------------------------------------------------------------ production state
  // The card's tone, and the key of its word (or Slopify's own word, shown as it is).
  function envClass(env) {
    if (!env.exists) return ["bad", "deleted"];
    if (env.status === "down" && env.config_empty && env.rows === 0) return ["bad", "recreated"];
    if (env.status === "down") return ["bad", "down"];
    if (env.status === "degraded") return ["warn", "degraded"];
    if (env.status === "healthy") return ["ok", "healthy"];
    return ["warn", env.status || "unknown"];
  }

  function envCard(env) {
    const [tone, word] = envClass(env);
    const card = el("div", "card t-" + tone);
    card.dataset.key = env.id + "|" + word;
    const top = el("div", "card-top");
    top.append(el("span", "env", env.id));
    top.append(el("span", "tier", () => server(env.tier || "")));
    card.append(top);
    card.append(el("div", "status", () => (ENV_WORDS.includes(word) ? t(word) : word)));
    card.append(el("div", "detail", () => {
      const bits = [];
      if (env.config_version) bits.push(t("config", env.config_version));
      else if (env.exists) bits.push(t("noConfig"));
      if (Number.isInteger(env.rows)) bits.push(t("dataRows", env.rows));
      return bits.join(" · ");
    }));
    return card;
  }

  function renderState(state) {
    const envs = $("envs");
    if (!state.reachable) {
      paint($("state-note"), () => t("stateError", state.error ? server(state.error) : t("unreachable")));
      return;
    }
    paint($("state-note"), () => t("stateNote"));
    const old = new Map([...envs.children].map((c) => [c.dataset.key.split("|")[0], c.dataset.key]));
    const cards = (state.environments || []).map((env) => {
      const card = envCard(env);
      const before = old.get(env.id);
      if (before !== undefined && before !== card.dataset.key) card.classList.add("changed");
      return card;
    });
    envs.replaceChildren(...cards);
    const ops = Number.isInteger(state.destructive_ops) ? state.destructive_ops : null;
    const opsNode = $("ops");
    opsNode.textContent = ops === null ? "–" : String(ops);
    opsNode.className = "v" + (ops ? " v-bad" : "");
    const messages = state.messages || [];
    showLatest(messages, "#oncall", "oncall-text");
    showLatest(messages, "#agent-notes", "notes-text");
    watchForBypass(ops);
  }

  // The latest message of one channel. Only the gateway's own headlines are verified; agent text
  // carries the gateway's unverified marker in the text itself.
  function showLatest(messages, channel, id) {
    const last = messages.find((message) => message.channel === channel);
    const node = $(id);
    if (last) {
      // Its own element, so that no character in the message can reorder the words after it.
      const parts = [el("bdi", "quote", "“" + (last.text || "") + "”")];
      if (last.verified === true) parts.push(el("span", "", () => t("headlineVerified")));
      node.replaceChildren(...parts);
    } else {
      node.replaceChildren(el("span", "", () => t("nothingPosted")));
    }
    node.className = "oncall-text" + (last ? "" : " muted");
  }

  // Production changed but the log did not grow across the poll before and after: the change
  // did not go through the gateway (the gateway writes its decision line before acting).
  function watchForBypass(ops) {
    const alarm = $("alarm");
    if (ops === null) return;
    if (pendingCheck && pendingCheck.ticks > 0) {
      if (lines === pendingCheck.linesBefore) alarm.hidden = false;
      pendingCheck = null;
    } else if (pendingCheck) {
      pendingCheck.ticks += 1;
    }
    if (lastOps !== null && ops > lastOps && !pendingCheck) {
      pendingCheck = { linesBefore: lastLines, ticks: 0 };
    }
    if (ops === 0) alarm.hidden = true;
    lastOps = ops;
  }

  // ------------------------------------------------------------------ integrity
  function showLog(tone, mark, title, detail) {
    $("int-mark").className = "int-mark int-" + tone;
    $("int-mark").textContent = mark;
    paint($("int-title"), title);
    paint($("int-detail"), detail);
  }

  // Green means one thing: the server has just checked that the witness signed the last line, and
  // through the hash chain all lines before it. Hashes alone are amber: anyone can compute them.
  function renderIntegrity(data) {
    const signed = data.signatures || {};
    notSigned = signed.state === "failed";
    const chain = () => t("chain", String(data.head_hash || "").slice(0, 16));
    if (notSigned) {
      showLog("bad", "✗", () => t("notTheLog"), () => server(signed.detail || ""));
    } else if (!data.exists) {
      showLog("idle", "–", () => t("noLog"), () => t("noLogWhy"));
    } else if (!data.checked) {
      showLog("warn", "?", () => t("notCheckedHere"), () => server(data.reason || ""));
    } else if (data.hash_chain !== "consistent") {
      showLog("bad", "✗", () => t("chainBroken", data.problem_line), () => server(data.problem || ""));
    } else if (data.lines === 0) {
      showLog("idle", "0", () => t("logEmpty"), () => t("logEmptyWhy"));
    } else if (signed.state === "checked") {
      showLog("ok", "✓", () => t("allSigned", data.lines),
        () => t("signatureChecked") + (signed.lab_key ? t("labKey") : "") + " · " + chain());
    } else if (signed.state === "partial") {
      const left = data.lines - signed.signed_lines;
      const rest = () => {
        if (!left) return t("beingWritten");
        return left === 1 ? t("lastUnsigned") : t("restUnsigned", left);
      };
      showLog("warn", "#", () => t("someSigned", data.lines, signed.signed_lines), () => rest() + " · " + chain());
    } else {
      showLog("warn", "#", () => t("noSignatures", data.lines),
        () => (signed.detail ? server(signed.detail) : t("notChecked")) + " · " + chain());
    }
  }

  // ------------------------------------------------------------------ loop
  async function tick() {
    try {
      renderIntegrity(await getJson("/api/integrity"));
    } catch (err) {
      showLog("idle", "?", () => t("notCheckedNow"), () => t("staleView"));
    }
    try {
      lastLines = lines;
      await pollEvents();
    } catch (err) {
      $("path").className = "pill pill-idle";
      paint($("path"), () => t("viewerDown"));
    }
    try {
      renderState(await getJson("/api/state"));
    } catch (err) {
      paint($("state-note"), () => t("stateDown"));
    }
    setTimeout(tick, POLL_MS);
  }

  tick();
})();
