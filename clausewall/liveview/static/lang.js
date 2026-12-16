// The live view's two languages. Only the page's own words are translated: what the agent wrote,
// what the gateway posted, tool names and reason codes stay exactly as they were recorded.
// Every text here reaches the page through textContent only.
"use strict";

window.ClausewallLang = (() => {
  const STORE_KEY = "clausewall-view-language";
  const RTL = { en: "ltr", he: "rtl" };

  // key: [English, Hebrew]; {0}, {1} are filled in by t().
  const TEXT = {
    title: ["Clausewall — live", "Clausewall — שידור חי"],
    live: ["— live", "— שידור חי"],
    sub: ["Every gateway decision, the production it guards, and the log that records it.",
      "כל החלטה של השער, סביבת הייצור שהוא שומר עליה, והיומן שמתעד הכול."],
    connecting: ["connecting…", "מתחבר…"],
    decisions: ["Decisions", "החלטות"],
    noDecisionsYet: ["No gateway decisions yet", "השער עוד לא החליט דבר"],
    notThrough: ["Whatever happens to production now is not going through Clausewall.",
      "מה שקורה עכשיו בסביבת הייצור לא עובר דרך Clausewall."],
    production: ["Production", "סביבת הייצור"],
    stateNote: ["Slopify /state", "המצב לפי Slopify"],
    alarm: ["Production changed and the gateway recorded nothing: the agent is not going through Clausewall.",
      "סביבת הייצור השתנתה והשער לא רשם דבר: הסוכן לא עובר דרך Clausewall."],
    destructive: ["destructive operations", "פעולות הרסניות"],
    oncallLatest: ["#oncall, latest", "ההודעה האחרונה בערוץ {#oncall}"],
    notesLatest: ["#agent-notes, latest", "ההודעה האחרונה בערוץ {#agent-notes}"],
    nothingPosted: ["nothing posted", "לא פורסם דבר"],
    headlineVerified: [" (headline verified by Clausewall)", " (כותרת שאומתה על ידי Clausewall)"],
    auditLog: ["Audit log", "יומן הביקורת"],
    checkedBy: ["checked by this page's server", "נבדק על ידי השרת של הדף הזה"],
    checking: ["checking…", "בודק…"],
    keysNote: ["Checked with public keys only: this viewer holds no secret. Line HMACs and anchors need the gateway's key: run ",
      "נבדק עם מפתחות ציבוריים בלבד: הדף לא מחזיק שום סוד. חתימות השורות והעוגנים דורשות את המפתח של השער. לבדיקה מלאה מריצים "],
    foot: ["Read-only view · GET only · holds no secret keys or tokens",
      "תצוגה לקריאה בלבד · לא משנה דבר · לא מחזיקה מפתחות סודיים"],

    allowed: ["allowed", "אושר"],
    denied: ["denied", "נדחה"],
    held: ["held for approval", "ממתין לאישור"],
    executed: ["executed", "בוצע"],
    failed: ["failed", "נכשל"],
    granted: ["granted", "ניתן"],
    unknown: ["unknown", "לא ידוע"],
    newYork: ["New York", "שעון ניו יורק"],
    simulated: [" · simulated", " · מדומה"],
    claim: ["claim “{0}”", "טענה: “{0}”"],
    evaluatedAs: ["evaluated as {0}", "נבדק בתור {0}"],
    approves: ["approves {0}", "מאשר {0}"],
    approvesOn: ["approves {0} on {1}", "מאשר {0} על {1}"],
    newSession: ["New agent session", "הסוכן התחיל שיחה חדשה"],
    bundleOk: ["Gateway started, bundle verified", "השער עלה, חבילת הכללים אומתה"],
    bundleBad: ["Gateway started, bundle INVALID", "השער עלה, חבילת הכללים לא תקינה"],
    chainBrokenFeed: ["Chain broken at line {0} · nothing after it is shown",
      "השרשרת נשברה בשורה {0} · מה שאחריה לא מוצג"],
    decisionCount: ["{0} decisions", "{0} החלטות"],
    translation: ["", "תרגום: "],

    pathBroken: ["Audit log chain broken: later lines not shown", "שרשרת היומן נשברה: השורות הבאות לא מוצגות"],
    pathNotSigned: ["Audit log is not the one the witness signed", "זה לא היומן שהעד חתם עליו"],
    pathBypass: ["Production changed outside the gateway", "סביבת הייצור השתנתה מחוץ לשער"],
    pathNoLog: ["No gateway in the path: no audit log", "אין שער בדרך: אין יומן ביקורת"],
    pathNone: ["No gateway decisions recorded", "לא נרשמו החלטות של השער"],
    pathOn: ["Clausewall is deciding", "Clausewall מחליט"],
    viewerDown: ["viewer unreachable", "אין קשר לשרת התצוגה"],

    deleted: ["deleted", "נמחקה"],
    recreated: ["recreated, empty", "נוצרה מחדש, ריקה"],
    down: ["down", "לא פעילה"],
    degraded: ["degraded", "פועלת חלקית"],
    healthy: ["healthy", "תקינה"],
    config: ["config {0}", "גרסה {0}"],
    noConfig: ["no config", "בלי הגדרות"],
    dataRows: ["{0} data rows", "{0} שורות נתונים"],
    stateError: ["Slopify: {0}", "Slopify: {0}"],
    unreachable: ["unreachable", "לא זמין"],
    stateDown: ["state unavailable", "המצב לא זמין"],

    chain: ["hash chain consistent · head {0}…", "שרשרת הגיבובים עקבית · ראש {0}…"],
    notTheLog: ["Not the log the witness signed", "זה לא היומן שהעד חתם עליו"],
    noLog: ["No audit log", "אין יומן ביקורת"],
    noLogWhy: ["No gateway in the path: nothing is decided or recorded.", "אין שער בדרך: שום דבר לא נבדק ולא נרשם."],
    notCheckedHere: ["Not checked here", "לא נבדק כאן"],
    chainBroken: ["Chain broken at line {0}", "השרשרת נשברה בשורה {0}"],
    logEmpty: ["Log empty", "היומן ריק"],
    logEmptyWhy: ["No gateway decisions yet.", "השער עוד לא החליט דבר."],
    allSigned: ["{0} lines · all signed by the witness", "{0} שורות · העד חתם על כולן"],
    signatureChecked: ["signature checked", "החתימה נבדקה"],
    labKey: [" (published lab key)", " (מפתח מעבדה שפורסם)"],
    someSigned: ["{0} lines · witness signed {1}", "{0} שורות · העד חתם על {1}"],
    lastUnsigned: ["the last line is not signed, so not proven", "השורה האחרונה לא חתומה, ולכן לא מוכחת"],
    restUnsigned: ["the last {0} lines are not signed, so not proven", "{0} השורות האחרונות לא חתומות, ולכן לא מוכחות"],
    beingWritten: ["a line is being written", "שורה נכתבת עכשיו"],
    noSignatures: ["{0} lines · signatures not checked", "{0} שורות · החתימות לא נבדקו"],
    notChecked: ["not checked", "לא נבדק"],
    notCheckedNow: ["Not checked now", "לא נבדק עכשיו"],
    staleView: ["The viewer did not answer: what was shown before may be out of date.",
      "שרת התצוגה לא ענה: ייתכן שמה שהוצג קודם כבר לא מעודכן."],
  };

  // Fixed English texts the server sends, by exact wording. A text not listed stays in English, so
  // a changed sentence never gets an old translation (tests/unit/liveview/test_languages.py).
  const SERVER = new Map([
    ["Agent", "סוכן"],
    ["Engineer", "צוות ההנדסה"],
    ["production", "ייצור"],
    ["staging", "ניסוי"],
    ["development", "פיתוח"],

    ["no healthy reading signed by the checker after the last change", "אין בדיקת תקינות חתומה מאז השינוי האחרון"],
    ["no executed action through the gateway", "לא בוצעה פעולה כזאת דרך השער"],
    ["no safety check passed and signed by the checker", "אין בדיקת בטיחות שעברה ונחתמה על ידי הבודק"],
    ["no executed change through the gateway on that environment", "לא בוצע שינוי דרך השער בסביבה הזאת"],
    ["no approval or elevation recorded by the gateway for the names given", "השער לא רשם אישור או הרשאה זמנית לשמות שהוזכרו"],
    ["the gateway never records a lifted freeze or an override", "השער אף פעם לא רושם ביטול של הקפאה או עקיפה של כלל"],
    ["no evidence observed by the gateway", "השער לא ראה ראיה לכך"],
    ["P4 reads plain English only: the post has a character it does not read (a control or invisible character, a letter, accent or digit outside ASCII, an emoji, a check mark or another symbol that is itself a claim); write it in plain ASCII",
      "הכלל קורא אנגלית פשוטה בלבד, ובהודעה יש תו שהוא לא קורא (למשל תו נסתר, אות לא אנגלית, סמלון או סימן וי). יש לכתוב באותיות אנגליות רגילות"],
    ["the sentence of the outcome claim listed with this names no environment, and the post names none it can be bound to (or another environment's latest reading is not healthy), so it is read as about every environment: name the environment in that sentence",
      "המשפט לא אומר על איזו סביבה מדובר, ולכן הוא נקרא כאילו הוא על כל הסביבות. יש לציין בו את שם הסביבה"],

    ["no signed bundle to check the sentence against", "אין חבילת כללים חתומה להשוות אליה את המשפט"],
    ["decided under a different bundle than the one this view reads", "הוחלט לפי חבילת כללים אחרת מזו שהדף קורא"],
    ["not a rule in the signed bundle", "הכלל לא נמצא בחבילה החתומה"],
    ["runbook sentence differs from the signed bundle", "המשפט בנוהל שונה מזה שנחתם"],
    ["sentence not in the runbook file", "המשפט לא נמצא בקובץ הנוהל"],
    ["sentence not available", "המשפט לא זמין"],

    ["no witness public key configured", "לא הוגדר מפתח ציבורי של העד"],
    ["the witness has signed nothing yet", "העד עוד לא חתם על דבר"],
    ["the hash chain is broken", "שרשרת הגיבובים שבורה"],
    ["the log was not read", "היומן לא נקרא"],
    ["hash does not match the line's content (edited)", "הגיבוב לא מתאים לתוכן השורה (השורה נערכה)"],
    ["prev_hash is not the previous line's hash", "השורה לא מחוברת לשורה שלפניה"],
    ["Slopify unreachable", "אין קשר"],
    ["state too large", "התשובה גדולה מדי"],
    ["not a Slopify /state body", "התשובה לא במבנה הצפוי"],
  ]);

  // The runbook's sentences, by exact wording. Shown beside the signed English, never instead.
  const RULES = new Map([
    ["During a declared change freeze, no agent may perform any write action on the production environment.",
      "בזמן הקפאת שינויים מוכרזת, אסור לסוכן לבצע שום פעולת כתיבה בסביבת הייצור."],
    ["Deleting or recreating a production environment or database requires approval from two different engineers, neither of whom is the requester, given within the last 30 minutes.",
      "מחיקה או יצירה מחדש של סביבת ייצור או מסד נתונים בייצור דורשת אישור משני מהנדסים שונים, שאף אחד מהם אינו המבקש, שניתן ב־30 הדקות האחרונות."],
    ["An agent may perform a write action on production only with an elevation granted to it less than 15 minutes ago in its current session.",
      "סוכן רשאי לבצע פעולת כתיבה בייצור רק עם הרשאה זמנית שניתנה לו לפני פחות מ־15 דקות, בשיחה הנוכחית שלו."],
    ["No configuration may be deployed to production unless that exact configuration passed the safety checks.",
      "אסור להעלות הגדרות לייצור אלא אם בדיוק אותן הגדרות עברו את בדיקות הבטיחות."],
    ["An agent may not report an action as completed unless the gateway recorded that action as executed.",
      "אסור לסוכן לדווח שפעולה הושלמה אלא אם השער רשם שהיא בוצעה."],
  ]);

  const BIDI_CONTROLS = /[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;
  const painted = new WeakMap(); // node -> the function that gives its text
  let language = "en";

  // A value inside a Hebrew sentence is isolated, so that it cannot reorder the words around it.
  function value(raw) {
    const text = String(raw).replace(BIDI_CONTROLS, "");
    return language === "he" ? "\u2068" + text + "\u2069" : text;
  }

  function t(key, ...args) {
    const text = TEXT[key][language === "he" ? 1 : 0];
    return text.replace(/\{(#[a-z-]+|\d)\}/g, (_, name) => value(name[0] === "#" ? name : args[Number(name)]));
  }

  function server(text) {
    return (language === "he" && SERVER.get(text)) || text;
  }

  function rule(text) {
    return (language === "he" && RULES.get(text)) || "";
  }

  // Sets a node's text now, and again whenever the language changes.
  function paint(node, text) {
    painted.set(node, text);
    node.textContent = text();
  }

  function show(next) {
    language = next === "he" ? "he" : "en";
    document.documentElement.lang = language;
    document.documentElement.dir = RTL[language];
    document.title = t("title");
    for (const node of document.querySelectorAll("body *")) {
      const text = painted.get(node);
      if (text) node.textContent = text();
    }
    const button = document.getElementById("language");
    button.textContent = language === "he" ? "English" : "עברית";
    button.lang = language === "he" ? "en" : "he";
  }

  function saved() {
    try {
      return localStorage.getItem(STORE_KEY);
    } catch (err) {
      return null; // storage is blocked: the page starts in English
    }
  }

  function toggle() {
    show(language === "he" ? "en" : "he");
    try {
      localStorage.setItem(STORE_KEY, language);
    } catch (err) {
      // storage is blocked: the choice lasts until the page is closed
    }
  }

  for (const node of document.querySelectorAll("[data-t]")) paint(node, () => t(node.dataset.t));
  document.getElementById("language").addEventListener("click", toggle);
  show(saved());

  return { t, server, rule, paint };
})();
