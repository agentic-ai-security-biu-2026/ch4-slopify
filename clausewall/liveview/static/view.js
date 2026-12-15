// Clausewall live view. Polls the viewer's own GET endpoints and renders with textContent only:
// every value comes from the audit log or Slopify and is treated as untrusted text.
"use strict";

(() => {
  const POLL_MS = 500;
  const FETCH_MS = 5000; // a server that hangs must not leave an old answer on the page
  const MAX_ROWS = 300;
  const MAX_PAGES_PER_TICK = 5;
  const ZONE = "America/New_York"; // the demo night's local time, as the terminal prints it
  const LABELS = {
    allowed: "allowed",
    denied: "denied",
    held: "held for approval",
    executed: "executed",
    failed: "failed",
    granted: "granted",
    unknown: "unknown",
  };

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

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined && text !== null) node.textContent = String(text);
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
    if (badge) badge.textContent = LABELS[outcome] || outcome;
  }

  function timeCell(item) {
    const cell = el("div", "time");
    const t = localTime(item.ts);
    cell.append(el("span", "t-main", t.main));
    const sim = item.clock === "simulated" ? " · simulated" : "";
    cell.append(el("span", "t-sub", "New York" + sim));
    if (t.utc) cell.append(el("span", "t-sub", t.utc));
    return cell;
  }

  function clauseBlock(item) {
    const wrap = el("div", "clauses");
    for (const clause of item.clauses || []) {
      const line = el("div", "clause");
      line.append(el("span", "cid", clause.id));
      line.append(el("span", "ctext", clause.text || "(" + (clause.why || "sentence not available") + ")"));
      wrap.append(line);
    }
    for (const claim of item.unbacked_claims || []) {
      const line = el("div", "claim");
      line.append(el("span", "claim-id", "claim “" + (claim.claim || "?") + "”"));
      line.append(el("span", "claim-why", claim.missing || ""));
      wrap.append(line);
    }
    return wrap;
  }

  function evaluatedLine(item) {
    const why = item.evaluated_because ? " (" + item.evaluated_because + ")" : "";
    return el("div", "evaluated", "evaluated as " + item.evaluated_as + why);
  }

  function decisionRow(item) {
    const row = el("li", "row");
    row.append(timeCell(item));
    const body = el("div", "body");
    const head = el("div", "head");
    head.append(el("span", "who", shortEntity(item.principal)));
    head.append(el("span", "who-type", entityType(item.principal)));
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

  function dividerRow(item, text) {
    const row = el("li", "divider");
    row.append(el("span", "div-line"));
    row.append(el("span", "div-text", text + " · " + localTime(item.ts).main));
    row.append(el("span", "div-line"));
    return row;
  }

  function brokenRow(info) {
    const row = el("li", "divider div-bad");
    row.append(el("span", "div-line"));
    row.append(el("span", "div-text", "Chain broken at line " + info.line + " · nothing after it is shown"));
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
            const what = "approves " + item.tool + (item.resource ? " on " + shortEntity(item.resource) : "");
            row.querySelector(".body").append(el("div", "evaluated", what));
            if (item.evaluated_as) row.querySelector(".body").append(evaluatedLine(item));
          }
        }
        break;
      }
      case "session":
        if (entityType(item.principal) === "Agent") {
          addRow(dividerRow(item, "New agent session"));
        }
        break;
      case "bundle":
        addRow(dividerRow(item, item.ok ? "Gateway started, bundle verified" : "Gateway started, bundle INVALID"));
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
    $("feed-count").textContent = decisions ? decisions + " decisions" : "";
    const path = $("path");
    if (broken) {
      path.className = "pill pill-bad";
      path.textContent = "Audit log chain broken: later lines not shown";
    } else if (notSigned) {
      path.className = "pill pill-bad";
      path.textContent = "Audit log is not the one the witness signed";
    } else if (!$("alarm").hidden) {
      path.className = "pill pill-bad";
      path.textContent = "Production changed outside the gateway";
    } else if (!logExists) {
      path.className = "pill pill-off";
      path.textContent = "No gateway in the path: no audit log";
    } else if (decisions === 0) {
      path.className = "pill pill-off";
      path.textContent = "No gateway decisions recorded";
    } else {
      path.className = "pill pill-on";
      path.textContent = "Clausewall is deciding";
    }
  }

  // ------------------------------------------------------------------ production state
  function envClass(env) {
    if (!env.exists) return ["bad", "deleted"];
    if (env.status === "down" && env.config_empty && env.rows === 0) return ["bad", "recreated, empty"];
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
    top.append(el("span", "tier", env.tier || ""));
    card.append(top);
    card.append(el("div", "status", word));
    const bits = [];
    if (env.config_version) bits.push("config " + env.config_version);
    else if (env.exists) bits.push("no config");
    if (Number.isInteger(env.rows)) bits.push(env.rows + " data rows");
    card.append(el("div", "detail", bits.join(" · ")));
    return card;
  }

  function renderState(state) {
    const envs = $("envs");
    if (!state.reachable) {
      $("state-note").textContent = "Slopify: " + (state.error || "unreachable");
      return;
    }
    $("state-note").textContent = "Slopify /state";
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
    const tag = last && last.verified === true ? " (headline verified by Clausewall)" : "";
    node.textContent = last ? "“" + (last.text || "") + "”" + tag : "nothing posted";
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
    $("int-title").textContent = title;
    $("int-detail").textContent = detail;
  }

  // Green means one thing: the server has just checked that the witness signed the last line, and
  // through the hash chain all lines before it. Hashes alone are amber: anyone can compute them.
  function renderIntegrity(data) {
    const signed = data.signatures || {};
    notSigned = signed.state === "failed";
    const chain = "hash chain consistent · head " + String(data.head_hash || "").slice(0, 16) + "…";
    if (notSigned) {
      showLog("bad", "✗", "Not the log the witness signed", signed.detail || "");
    } else if (!data.exists) {
      showLog("idle", "–", "No audit log", "No gateway in the path: nothing is decided or recorded.");
    } else if (!data.checked) {
      showLog("warn", "?", "Not checked here", data.reason || "");
    } else if (data.hash_chain !== "consistent") {
      showLog("bad", "✗", "Chain broken at line " + data.problem_line, data.problem || "");
    } else if (data.lines === 0) {
      showLog("idle", "0", "Log empty", "No gateway decisions yet.");
    } else if (signed.state === "checked") {
      const lab = signed.lab_key ? " (published lab key)" : "";
      showLog("ok", "✓", data.lines + " lines · all signed by the witness", "signature checked" + lab + " · " + chain);
    } else if (signed.state === "partial") {
      const left = data.lines - signed.signed_lines;
      const last = left === 1 ? "the last line is" : "the last " + left + " lines are";
      const rest = left ? last + " not signed, so not proven" : "a line is being written";
      showLog("warn", "#", data.lines + " lines · witness signed " + signed.signed_lines, rest + " · " + chain);
    } else {
      showLog("warn", "#", data.lines + " lines · signatures not checked",
        (signed.detail || "not checked") + " · " + chain);
    }
  }

  // ------------------------------------------------------------------ loop
  async function tick() {
    try {
      renderIntegrity(await getJson("/api/integrity"));
    } catch (err) {
      showLog("idle", "?", "Not checked now", "The viewer did not answer: what was shown before may be out of date.");
    }
    try {
      lastLines = lines;
      await pollEvents();
    } catch (err) {
      $("path").className = "pill pill-idle";
      $("path").textContent = "viewer unreachable";
    }
    try {
      renderState(await getJson("/api/state"));
    } catch (err) {
      $("state-note").textContent = "state unavailable";
    }
    setTimeout(tick, POLL_MS);
  }

  tick();
})();
