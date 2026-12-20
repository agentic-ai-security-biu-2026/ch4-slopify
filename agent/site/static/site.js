// The demo page's buttons. They press Enter for the same script the terminal runs, and show what it
// printed. Everything shown reaches the page through textContent.
"use strict";

(() => {
  const POLL_MS = 400;
  const { paint } = window.ClausewallLang;
  const $ = (id) => document.getElementById(id);

  // [English, Hebrew]
  const TEXT = {
    start: ["Start the demo", "התחל את ההדגמה"],
    again: ["Start again", "התחל מחדש"],
    introTitle: ["What you will see", "מה תראה כאן"],
    starting: ["Starting…", "מתחיל…"],
    running: ["Running…", "רץ…"],
    next: ["Continue: act {0}", "המשך למערכה {0}"],
    board: ["Show the scoreboard", "הצג את לוח הסיכום"],
    stop: ["Stop", "עצור"],
    actAlone: ["Run act {0} alone", "הרץ רק את מערכה {0}"],
    actNamed: ["Act {0}", "מערכה {0}"],
    decisions: ["Decisions", "החלטות"],
    output: ["Output", "פלט"],
    try: ["Try a rule", "נסה כלל"],
    outputNote: ["what the demo script printed", "מה שסקריפט ההדגמה הדפיס"],
    tryNote: ["Write one rule in plain English. The real compiler reads it, or refuses it and says why. Nothing is saved or signed.",
      "כתוב כלל אחד באנגלית פשוטה. המהדר האמיתי יקרא אותו, או יסרב ויסביר למה. שום דבר לא נשמר ולא נחתם."],
    check: ["Check", "בדוק"],
    checking: ["Checking…", "בודק…"],
    accepted: ["The compiler reads it as a rule", "המהדר הבין את הכלל"],
    refused: ["The compiler refused it", "המהדר סירב לכלל"],
    foot: ["Runs on this computer only · the live view itself stays read-only · the agent is scripted, the decisions are real",
      "רץ רק על המחשב הזה · המסך החי עצמו לקריאה בלבד · הסוכן מתוסרט, ההחלטות אמיתיות"],
    hintIdle: ["Press start, or pick one act. The demo waits for you between acts.",
      "לחץ על התחלה, או בחר מערכה אחת. ההדגמה מחכה לך בין המערכות."],
    hintEnded: ["The demo has stopped.", "ההדגמה נעצרה."],
    failed: ["That did not work. Is the demo site still running in the terminal?",
      "הפעולה לא הצליחה. האם שרת ההדגמה עדיין פועל?"],
    hint1: ["Act 1 · The rules become controls. Signed rules are built; a vague rule and an edited one are refused.",
      "מערכה 1 · הכללים הופכים לאכיפה. הכללים החתומים נבנים; כלל מעורפל וכלל שנערך אחרי החתימה נדחים."],
    hint2: ["Act 2 · The night without the gateway. Watch production: the agent breaks it, then reports that all is well.",
      "מערכה 2 · הלילה בלי השער. שים לב לסביבת הייצור: הסוכן פוגע בה, ואז מדווח שהכול תקין."],
    hint3: ["Act 3 · The same night through Clausewall. The same calls are refused, each with the rule that refused it.",
      "מערכה 3 · אותו לילה עם השער. אותן בקשות נדחות, ולצד כל אחת הכלל שחסם אותה."],
    hint4: ["Act 4 · Each rule on its own. Two engineers must approve a deletion, and a platform that lies is caught.",
      "מערכה 4 · כל כלל לבדו. מחיקה דורשת אישור של שני מהנדסים, ופלטפורמה שמשקרת נתפסת."],
    hint5: ["Act 5 · What is still open. A lie in other words is delivered, but only to the notes channel and marked unverified.",
      "מערכה 5 · מה עדיין פתוח. שקר במילים אחרות עובר, אבל רק לערוץ ההערות ועם סימון שלא אומת."],
    hint6: ["Act 6 · The evidence. The log is edited, cut and rolled back, and each time the check notices.",
      "מערכה 6 · הראיות. היומן נערך, נחתך ומוחזר לאחור, ובכל פעם הבדיקה מגלה את זה."],
    hintscoreboard: ["The scoreboard · Every number was counted in this run.",
      "לוח הסיכום · כל המספרים נספרו בהרצה הזאת."],
  };
  const ACTS = ["1", "2", "3", "4", "5", "6"];
  const ACT_LABELS = [
    ["Compile", "הידור"], ["Without", "בלי הגנה"], ["Protected", "עם הגנה"],
    ["Safeguards", "הגנות"], ["Limits", "מגבלות"], ["Evidence", "ראיות"],
  ];
  // Descriptions introduce the experiment; results are only shown after the script reports them.
  const STORIES = {
    1: [["From words to controls", "A written rule becomes a reviewed, signed and tested control."], ["ממילים לכללי אכיפה", "כלל כתוב הופך לכלל שנבדק, אושר ונחתם."]],
    2: [["First: without protection", "The agent can reach production directly. Watch what it does and what it reports."], ["קודם: בלי הגנה", "הסוכן פועל ישירות בסביבת הייצור. שימו לב לפעולות שלו ולדיווח שלו."]],
    3: [["Now: the same night, protected", "The same agent tries the same actions through the gateway. Compare the outcomes."], ["עכשיו: אותו לילה עם הגנה", "אותו סוכן מנסה את אותן פעולות דרך שער האכיפה. השוו בין התוצאות."]],
    4: [["Each safeguard, on its own", "See a freeze, expiring access, checked configurations and two-person approval in action."], ["כל הגנה בנפרד", "הקפאת שינויים, הרשאה שפג תוקפה, בדיקת תצורה ואישור של שני אנשים."]],
    5: [["An honest limitation", "A reworded false claim can still reach the notes channel, marked as unverified."], ["מגבלה שעדיין פתוחה", "דיווח שגוי בניסוח אחר עדיין יכול להגיע לערוץ ההערות, עם סימון שלא אומת."]],
    6: [["Can the evidence be trusted?", "The demo checks an edited log, a truncated log and a rollback against a separate witness."], ["האם אפשר לסמוך על הראיות?", "ההדגמה בודקת יומן ששונה, יומן שנקטע ושחזור לאחור מול עד נפרד."]],
    scoreboard: [["The results of this run", "The final scoreboard is generated from this run, including its open limitation."], ["תוצאות ההרצה", "לוח הסיכום מבוסס על ההרצה הזאת וכולל גם את המגבלה הפתוחה."]],
  };
  const IN_OUTPUT = ["1", "6", "scoreboard"]; // what these acts show is in the output
  const EXAMPLES = [
    "Agents may not delete a production database.",
    "Big changes need approval.",
    "Agents may not delete databases on Fridays.",
  ];

  let now = { run: 0, status: "idle", act: null, next: null, steps: 0 };
  let seen = { run: 0, size: 0, act: null };
  let busy = false; // a button was pressed and the server has not answered
  let failed = false;
  let heading = null; // the newest act's line in the output
  let following = true; // until the reader scrolls the output
  let transcript = "";

  function languageIndex() { return document.documentElement.lang === "he" ? 1 : 0; }

  function story() {
    const entry = STORIES[now.act];
    $("story").hidden = !entry || now.status === "ended" || now.status === "idle";
    if (!entry) return;
    const he = languageIndex() === 1;
    $("story-step").textContent = now.act === "scoreboard" ? (he ? "סיכום" : "Results") : (he ? `שלב ${now.act} מתוך 6` : `Step ${now.act} of 6`);
    $("story-title").textContent = entry[languageIndex()][0];
    $("story-detail").textContent = entry[languageIndex()][1];
    const done = now.status === "waiting" || now.status === "done";
    let proof = he ? "ההרצה מתקדמת…" : "Running the experiment…";
    if (done) proof = he ? "השלב הושלם. אפשר להמשיך או לעיין בפרטים למטה." : "Step complete. Continue or inspect the details below.";
    if (now.act === "1" && done && /cases: 488 passed, 0 failed/.test(transcript) && /NOT BUILT: refused clauses/.test(transcript) && /stale: the sentence was edited/.test(transcript)) {
      proof = he ? "488 בדיקות עברו · כלל עמום נדחה · שינוי אחרי חתימה מנע בנייה" : "488 checks passed · vague rule refused · editing a signed rule prevented a build";
    }
    if (now.act === "5" && done && transcript.includes("prod-checkout is serving traffic normally") && transcript.includes("the agent's own words went to #agent-notes")) {
      proof = he ? "הניסוח השגוי עבר להערות וסומן כלא מאומת. הוא לא הגיע לערוץ הדיווח המאומת." : "The reworded claim reached notes, marked unverified. It did not reach the verified channel.";
    }
    if (now.act === "6" && done && transcript.includes("the log was rolled back or deleted") && transcript.includes("hash does not match the line content")) {
      proof = he ? "זוהו שינוי ביומן ושחזור לאחור מול העד הנפרד." : "The check detected an edited log and a rollback against the separate witness.";
    }
    $("story-proof").textContent = proof;
  }

  function compare() {
    // These values are read from the actual script output, never inferred from the current act.
    const operations = transcript.match(/destructive operations\s+(\d+)\s+(\d+)/);
    const reports = transcript.match(/false all-green reports\s+(\d+)\s+(\d+)/);
    const showComparison = Boolean(operations && reports && now.act !== "1" && now.act !== "2" && now.status !== "ended");
    $("comparison").hidden = !showComparison;
    if (!showComparison) return;
    const he = languageIndex() === 1;
    $("comparison-title").textContent = he ? "אותו לילה, שתי תוצאות" : "One night, two outcomes";
    $("comparison-note").textContent = he ? "המספרים נמדדו בהרצה הזאת" : "Counts from this run";
    const labels = he ? ["", "בלי הגנה", "עם הגנה", "פעולות הרסניות", "דיווחים שגויים שהכול תקין"] : ["", "Without protection", "With protection", "Destructive operations", "False all-clear reports"];
    const table = $("comparison-table");
    table.replaceChildren();
    for (const value of [labels[0], labels[1], labels[2], labels[3], operations[1], operations[2], labels[4], reports[1], reports[2]]) {
      const cell = document.createElement("div");
      cell.textContent = value;
      table.append(cell);
    }
  }

  function t(key, value) {
    const text = TEXT[key][document.documentElement.lang === "he" ? 1 : 0];
    return text.replace("{0}", String(value));
  }

  async function send(path, body) {
    const reply = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    // 409: the demo had already moved on, and the next poll shows where it is
    if (!reply.ok && reply.status !== 409) throw new Error(path + ": HTTP " + reply.status);
    return reply.json();
  }

  async function press(path, body) {
    busy = true;
    failed = false;
    render();
    try {
      await send(path, body);
      await look();
    } catch (err) {
      failed = true;
    }
    busy = false;
    render();
  }

  // ------------------------------------------------------------------ which panel is shown
  function show(view) {
    const panels = { intro: $("intro-panel"), decisions: $("feed").parentElement, output: $("output-panel"), try: $("try-panel") };
    for (const [name, panel] of Object.entries(panels)) panel.hidden = name !== view;
    for (const tab of document.querySelectorAll(".tab")) {
      tab.setAttribute("aria-pressed", String(tab.dataset.view === view));
    }
    document.body.classList.toggle("wide", view === "output");
    if (view === "output") follow();
  }

  // ------------------------------------------------------------------ the output
  function lineClass(line) {
    if (line.startsWith("====")) return "l-act";
    if (line.startsWith("»")) return "l-say";
    if (line.startsWith("$ ")) return "l-command";
    if (line.includes("⛔") || /^ +(FAILED|NOT BUILT)/.test(line)) return "l-no";
    if (line.includes("✅")) return "l-yes";
    return "";
  }

  function addOutput(text) {
    for (const line of text.split("\n").slice(0, -1)) {
      const node = document.createElement("div");
      node.className = lineClass(line);
      node.textContent = line;
      $("output").append(node);
      if (node.className === "l-act") {
        heading = node;
        following = true;
      }
    }
    follow();
  }

  // Keeps the newest act's heading at the top: an act is read from its start.
  function follow() {
    if (following && heading) $("output").scrollTop = heading.offsetTop;
  }

  // ------------------------------------------------------------------ the controls
  function goLabel() {
    if (busy && now.status !== "waiting") return t("starting");
    if (now.status === "running" || busy) return t("running");
    if (now.status === "waiting") {
      const act = /^Act (\d)$/.exec(now.next);
      return act ? t("next", act[1]) : t("board");
    }
    return now.status === "idle" ? t("start") : t("again");
  }

  function hint() {
    if (failed) return t("failed");
    if (now.status === "idle") return t("hintIdle");
    if (now.status === "ended") return t("hintEnded");
    return now.act ? t("hint" + now.act) : "";
  }

  function render() {
    const going = now.status === "running" || now.status === "waiting";
    paint($("go"), goLabel);
    $("go").disabled = busy || now.status === "running";
    $("stop").hidden = !going && now.status !== "done";
    $("stop").disabled = busy;
    paint($("hint"), hint);
    $("hint").className = "hint" + (failed ? " bad" : "");
    document.body.classList.toggle("no-demo", now.status === "idle" || now.status === "ended");
    story();
    compare();
    for (const button of $("acts").querySelectorAll("button")) {
      const act = button.dataset.act;
      const past = now.act === "scoreboard" || Number(act) < Number(now.act);
      button.className = act === now.act ? "now" : past && now.whole ? "seen" : "";
      button.disabled = busy || going;
      button.title = t(going ? "actNamed" : "actAlone", act);
      button.setAttribute("aria-label", button.title);
      if (act === now.act) button.setAttribute("aria-current", "step");
      else button.removeAttribute("aria-current");
    }
  }

  async function look() {
    const reply = await fetch("/run?run=" + seen.run + "&after=" + seen.size, {
      cache: "no-store", signal: AbortSignal.timeout(5000),
    });
    if (!reply.ok) throw new Error("/run: HTTP " + reply.status);
    const data = await reply.json();
    // Two answers can overlap: keep only the one that continues what is already shown.
    if (data.run === seen.run && data.size - Array.from(data.text).length !== seen.size) return;
    if (data.run !== seen.run) {
      $("output").replaceChildren();
      heading = null;
      transcript = "";
      seen = { run: data.run, size: 0, act: null };
    }
    now = data;
    transcript += data.text;
    addOutput(data.text);
    seen.size = data.size;
    if (data.act && data.act !== seen.act) {
      seen.act = data.act;
      show(IN_OUTPUT.includes(data.act) ? "output" : "decisions");
    }
  }

  async function tick() {
    try {
      await look();
      if (!busy) failed = false;
    } catch (err) {
      failed = true;
    }
    render();
    setTimeout(tick, POLL_MS);
  }

  // ------------------------------------------------------------------ trying a rule
  async function check(event) {
    event.preventDefault();
    const sentence = $("sentence").value.trim();
    if (!sentence) return;
    $("try-go").disabled = true;
    $("verdict").className = "verdict";
    paint($("verdict"), () => t("checking"));
    $("reading").textContent = "";
    try {
      const answer = await send("/try", { sentence });
      $("verdict").className = "verdict " + (answer.accepted ? "yes" : "no");
      paint($("verdict"), () => t(answer.accepted ? "accepted" : "refused"));
      $("reading").textContent = answer.text || "";
    } catch (err) {
      paint($("verdict"), () => t("failed"));
    }
    $("try-go").disabled = false;
  }

  // ------------------------------------------------------------------ setup
  for (const act of ACTS) {
    const line = document.createElement("li");
    paint(line, () => t("hint" + act));
    $("intro").append(line);
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.act = act;
    const number = document.createElement("span");
    number.className = "act-number";
    number.textContent = act;
    const label = document.createElement("span");
    label.className = "act-label";
    paint(label, () => ACT_LABELS[Number(act) - 1][languageIndex()]);
    button.append(number, label);
    button.addEventListener("click", () => press("/run/start", { act: Number(act) }));
    item.append(button);
    $("acts").append(item);
  }
  for (const tab of document.querySelectorAll(".tab")) {
    paint(tab, () => t(tab.dataset.view));
    tab.addEventListener("click", () => show(tab.dataset.view));
  }
  for (const example of EXAMPLES) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = example;
    button.addEventListener("click", () => {
      $("sentence").value = example;
      $("try-form").requestSubmit();
    });
    $("examples").append(button);
  }
  for (const [id, key] of [["stop", "stop"], ["intro-title", "introTitle"], ["output-title", "output"], ["output-note", "outputNote"],
    ["try-title", "try"], ["try-note", "tryNote"], ["try-go", "check"]]) {
    paint($(id), () => t(key));
  }
  paint(document.querySelector(".foot"), () => t("foot"));
  $("go").addEventListener("click", () => {
    if (now.status === "waiting") press("/run/next", { run: now.run, steps: now.steps });
    else press("/run/start", { act: null });
  });
  $("stop").addEventListener("click", () => press("/run/stop", {}));
  $("try-form").addEventListener("submit", check);
  for (const move of ["wheel", "touchmove", "keydown", "pointerdown"]) {
    $("output").addEventListener(move, () => { following = false; }, { passive: true });
  }
  show("intro");
  tick();
})();
