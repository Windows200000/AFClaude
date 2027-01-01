// Generated from decision_compaction.card() with made-up entries, so that the preview shows exactly the shape
// the server sends (D-714). One example of each case.
import type { CardData } from "../views/tidyModel.ts";

export interface Spec {
  /** The sample's entries it is about, by title: it shows only while all of them are there. */
  readonly titles: readonly string[];
  /** What approving it does to the sample: entries that go, and the first one's new words or search words. */
  readonly gone: readonly string[];
  readonly change: "words" | "keywords" | null;
  readonly next: string | readonly string[] | null;
  readonly stale: string | null;
  readonly card: CardData;
}

export const GARDEN_CARDS: readonly Spec[] = [
  { titles: ["Water in the morning", "No watering in the heat"], gone: ["No watering in the heat"], change: "words",
    next: "Water in the morning before we leave the house.\nNo watering when it is hot at midday, the leaves burn.", stale: null,
    card: {
      kind: "merge",
      heading: "Merge",
      what: "D-025, D-026 become one entry, D-025.",
      lines: ["Your words: 9 of 29 go", "Claude's summary goes"],
      reason: "Both say when to water. Your two sentences become one entry.",
      sentence: "Two wishes about when to water become one entry.",
      dropped: [{"who": "yours", "pieces": [[["Please", true], [" water in the morning", false]], [["Go and look up how others do it.", true]]]}],
      replacedBy: [{"kind": "replaced", "title": "Water in the morning", "pieces": ["Water in the morning before we leave the house.\nNo watering when it is hot at midday, the leaves burn."]}],
      rows: [
        {"type": "from", "label": "Your words, merged", "pieces": [["D-025", "Water in the morning before we leave the house."], ["D-026", "\nNo watering when it is hot at midday, the leaves burn."]]},
        {"type": "lost", "label": "Your words: goes from D-025", "texts": ["Please"]},
        {"type": "lost", "label": "Your words: goes from D-026", "texts": ["Go and look up how others do it."]},
        {"type": "gone", "label": "Claude's summary goes (12 characters)", "text": "Water early."},
      ],
      full: [
        {"title": "D-025 now", "text": "### D-025 Water in the morning\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Summary:** Water early.\n- **Owner's words:** \"Please water in the morning before we leave the house.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-026 now", "text": "### D-026 No watering in the heat\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"No watering when it is hot at midday, the leaves burn. Go and look up how others do it.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-025 after approval", "text": "### D-025 Water in the morning\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Water in the morning before we leave the house.\nNo watering when it is hot at midday, the leaves burn.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 74,
      globalNote: null,
      staleWhy: null,
    } },
  { titles: ["Frost warnings by evening"], gone: [], change: "words",
    next: "Frost: tell me the evening before, not on the morning when it's too late.", stale: null,
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-013: shorter text.",
      lines: ["Your words: 6 of 15 go, 5 new"],
      reason: "Your words, shorter, with the typos fixed; that the morning is too late stays.",
      sentence: "Your frost wish, shorter and with the typos fixed.",
      dropped: [{"who": "yours", "pieces": [[["Tell me abotu frost the evning", true], [" before, not on ", false], ["teh", true], [" morning when its too", false]]]}],
      replacedBy: [],
      rows: [
        {"type": "diff", "label": "Your words", "parts": [["del", "Tell me abotu frost the evning before, not on teh morning when its too late."], ["ins", " Frost: tell me the evening before, not on the morning when it's too late."]]},
      ],
      full: [
        {"title": "D-013 now", "text": "### D-013 Frost warnings by evening\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Tell me abotu frost the evning before, not on teh morning when its too late.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-013 after approval", "text": "### D-013 Frost warnings by evening\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Frost: tell me the evening before, not on the morning when it's too late.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 3,
      globalNote: null,
      staleWhy: null,
    } },
  { titles: ["Bed plan for Saturday"], gone: ["Bed plan for Saturday"], change: null,
    next: null, stale: null,
    card: {
      kind: "remove",
      heading: "Remove",
      what: "D-027 goes away: it was a one-off that is over.",
      lines: ["Your words: all 12 go with the entry", "A one-off that is over"],
      reason: "A single request that was carried out: the plan was printed. It sets no rule.",
      sentence: "A single print of the bed plan, done and over.",
      dropped: [{"who": "yours", "pieces": [[["Print me the bed plan for this Saturday's planting, just this once.", true]]]}],
      replacedBy: [],
      rows: [
        {"type": "entry", "label": "D-027 goes", "title": "Bed plan for Saturday", "what": "Your words", "text": "Print me the bed plan for this Saturday's planting, just this once.", "also": []},
      ],
      full: [
        {"title": "D-027 now", "text": "### D-027 Bed plan for Saturday\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Print me the bed plan for this Saturday's planting, just this once.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 88,
      globalNote: null,
      staleWhy: null,
    } },
  { titles: ["Plants by their common names"], gone: [], change: "keywords",
    next: ["latin name", "plant names"], stale: null,
    card: {
      kind: "categories",
      heading: "Better categories",
      what: "D-007: other topics or search words.",
      lines: ["Your words stay exactly as they are", "Search words: +2, -1"],
      reason: "Someone looking for the Latin name now finds it. What was decided stays.",
      sentence: "Looking for the Latin name now finds this; what was decided stays.",
      dropped: [],
      replacedBy: [],
      rows: [
        {"type": "list", "label": "Search words", "added": ["latin name", "plant names"], "removed": ["tomatoes"]},
      ],
      full: [
        {"title": "D-007 now", "text": "### D-007 Plants by their common names\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Show tomatoes as tomatoes, the Latin name only when I open the plant.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "Search words after approval", "text": "latin name, plant names"},
      ],
      saved: 0,
      globalNote: null,
      staleWhy: null,
    } },
  { titles: ["Dates as day and month"], gone: [], change: "words",
    next: "Dates as 3 April, never 04/03. Half of us read that the wrong way round.", stale: "it has changed since this was proposed",
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-024: shorter text.",
      lines: ["Your words: 2 of 17 go", "Claude's summary goes, it repeats your words"],
      reason: "The summary repeats your words. Only \"Write\" and \"as\" go.",
      sentence: "How dates are written, shorter; the summary only repeats your words.",
      dropped: [{"who": "yours", "pieces": [[["Write", true], [" dates as 3 April, never ", false], ["as", true], [" 04/03. Half of us", false]]]}],
      replacedBy: [],
      rows: [
        {"type": "diff", "label": "Your words", "parts": [["del", "Write dates"], ["ins", " Dates"], ["same", " as 3 April, never"], ["del", " as"], ["same", " 04/03. Half of us read that the wrong way round."]]},
        {"type": "gone", "label": "Claude's summary goes (35 characters)", "text": "Dates are written as day and month."},
      ],
      full: [
        {"title": "D-024 now", "text": "### D-024 Dates as day and month\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Summary:** Dates are written as day and month.\n- **Owner's words:** \"Write dates as 3 April, never as 04/03. Half of us read that the wrong way round.\"\n- **Source:** Said in Garden planner\n- **Status:** active\n- **Interpretation (task-manager, not binding):** This goes for reminders and printed pages too, not only the list."},
        {"title": "D-024 after approval", "text": "### D-024 Dates as day and month\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Dates as 3 April, never 04/03. Half of us read that the wrong way round.\"\n- **Source:** Said in Garden planner\n- **Status:** active\n- **Interpretation (task-manager, not binding):** This goes for reminders and printed pages too, not only the list."},
      ],
      saved: 44,
      globalNote: null,
      staleWhy: null,
    } },
  { titles: ["Printed bed plan"], gone: [], change: "words",
    next: "Print the bed plan with big letters.", stale: null,
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-031: shorter text.",
      lines: ["2 sentences of yours go"],
      reason: "Two other entries say the same about dates and lengths.",
      sentence: "Your bed plan wish, without what two other decisions say.",
      dropped: [{"who": "yours", "pieces": [[["Write dates as 3 April on it.", true]], [["Use centimetres everywhere on it.", true]]]}],
      replacedBy: [
        {"kind": "already", "title": "Dates as day and month", "pieces": ["Write dates as 3 April, never as 04/03. Half of us read that the wrong way round."]},
        {"kind": "already", "title": "Centimetres everywhere", "pieces": ["Use centimetres everywhere, also for the old beds we measured in inches."]},
      ],
      rows: [
        {"type": "diff", "label": "Your words", "parts": [["same", "Print the bed plan with big letters."], ["del", " Write dates as 3 April on it. Use centimetres everywhere on it."]]},
      ],
      full: [
        {"title": "D-031 now", "text": "### D-031 Printed bed plan\n- **Type:** owner\n- **Owner's words:** \"Print the bed plan with big letters. Write dates as 3 April on it. Use centimetres everywhere on it.\"\n- **Status:** active"},
        {"title": "D-031 after approval", "text": "### D-031 Printed bed plan\n- **Type:** owner\n- **Owner's words:** \"Print the bed plan with big letters.\"\n- **Status:** active"},
      ],
      saved: 64,
      globalNote: null,
      staleWhy: null,
    } },
];

export const COMMON_CARDS: readonly Spec[] = [
  { titles: ["Short answers first"], gone: [], change: "words",
    next: "Answer in 2-3 lines. If I want the long version I'll ask.", stale: null,
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-023: shorter text.",
      lines: ["Your words: 10 of 18 go, 4 new"],
      reason: "Read in every project, so shorter helps everywhere.",
      sentence: "Your wish for short answers, in fewer words.",
      dropped: [{"who": "yours", "pieces": [[["Answer me in", true], [" two or three lines.", false]], [["I will ask for it.", true]]]}],
      replacedBy: [],
      rows: [
        {"type": "diff", "label": "Your words", "parts": [["del", "Answer me in two or three lines."], ["ins", " Answer in 2-3 lines."], ["same", " If I want the long version"], ["del", " I will ask for it."], ["ins", " I'll ask."]]},
      ],
      full: [
        {"title": "D-023 now", "text": "### D-023 Short answers first\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Answer me in two or three lines. If I want the long version I will ask for it.\"\n- **Source:** Said in Garden planner\n- **Status:** active\n- **Interpretation (task-manager, not binding):** Two or three lines means the first screen of a phone, not a hard count."},
        {"title": "D-023 after approval", "text": "### D-023 Short answers first\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Answer in 2-3 lines. If I want the long version I'll ask.\"\n- **Source:** Said in Garden planner\n- **Status:** active\n- **Interpretation (task-manager, not binding):** Two or three lines means the first screen of a phone, not a hard count."},
      ],
      saved: 21,
      globalNote: "It applies to every project.",
      staleWhy: null,
    } },
  { titles: ["Nothing loud before nine"], gone: [], change: null,
    next: null, stale: null,
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-014: shorter text.",
      lines: ["Your words stay exactly as they are", "Claude's summary goes, it repeats your words"],
      reason: "The summary only repeats your words.",
      sentence: "Quiet before nine: the summary only repeats your words.",
      dropped: [],
      replacedBy: [],
      rows: [
        {"type": "gone", "label": "Claude's summary goes (48 characters)", "text": "No notifications before 9:00; night events wait."},
      ],
      full: [
        {"title": "D-014 now", "text": "### D-014 Nothing loud before nine\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Summary:** No notifications before 9:00; night events wait.\n- **Owner's words:** \"No notices befor nine in the morning. Whatever happend at night can wait.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-014 after approval", "text": "### D-014 Nothing loud before nine\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"No notices befor nine in the morning. Whatever happend at night can wait.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 48,
      globalNote: "It applies to every project.",
      staleWhy: null,
    } },
  { titles: ["Dark by default"], gone: ["Dark by default"], change: null,
    next: null, stale: null,
    card: {
      kind: "remove",
      heading: "Remove",
      what: "D-010 goes away: D-029 says what holds now.",
      lines: ["Your words: all 9 go with the entry"],
      reason: "The later wish replaced the fixed dark start.",
      sentence: "Your later wish, light or dark as your phone is set, replaced the dark start.",
      dropped: [{"who": "yours", "pieces": [[["Start everything dark. Light only", true], [" if I switch ", false], ["it.", true]]]}],
      replacedBy: [{"kind": "replaced", "title": "Light and dark as the phone is set", "pieces": ["Actually take light or dark from how my phone is set, and remember it if I switch."]}],
      rows: [
        {"type": "entry", "label": "D-010 goes", "title": "Dark by default", "what": "Your words", "text": "Start everything dark. Light only if I switch it.", "also": []},
        {"type": "entry", "label": "D-029 holds now", "title": "Light and dark as the phone is set", "what": "Your words", "text": "Actually take light or dark from how my phone is set, and remember it if I switch.", "also": []},
      ],
      full: [
        {"title": "D-010 now", "text": "### D-010 Dark by default\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Start everything dark. Light only if I switch it.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-029 holds now", "text": "### D-029 Light and dark as the phone is set\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Actually take light or dark from how my phone is set, and remember it if I switch.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 64,
      globalNote: "It applies to every project.",
      staleWhy: null,
    } },
  { titles: ["A copy before every import"], gone: [], change: null,
    next: null, stale: null,
    card: {
      kind: "merge",
      heading: "Merge",
      what: "D-008, D-030 become one entry, D-008.",
      lines: ["Your words: all stay, only punctuation, quote marks or their order change", "New title"],
      reason: "Both are about the safety copies.",
      sentence: "Making safety copies and keeping three become one entry.",
      dropped: [],
      replacedBy: [],
      rows: [
        {"type": "diff", "label": "Title", "parts": [["del", "A copy before every import"], ["ins", " A copy before every import, the last three kept"]]},
        {"type": "from", "label": "Your words, merged", "pieces": [["D-008", "Make a safety copy before anything imports or converts data."], ["D-030", "\nAnd keep the last 3 copies, never fewer."]]},
        {"type": "note", "text": "Nothing of your words is lost."},
      ],
      full: [
        {"title": "D-008 now", "text": "### D-008 A copy before every import\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Make a safety copy before anything imports or converts data.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-030 now", "text": "### D-030 Keep three copies\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"And keep the last 3 copies, never fewer.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-008 after approval", "text": "### D-008 A copy before every import, the last three kept\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Make a safety copy before anything imports or converts data.\nAnd keep the last 3 copies, never fewer.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: -5,
      globalNote: "It applies to every project.",
      staleWhy: null,
    } },
  { titles: ["Nothing that costs money"], gone: [], change: null,
    next: null, stale: null,
    card: {
      kind: "shorten",
      heading: "Shorten",
      what: "D-018: shorter text.",
      lines: ["1 sentence of yours goes"],
      reason: "One sentence says nothing to follow.",
      sentence: "One sentence of yours that asks for nothing goes.",
      dropped: [{"who": "yours", "pieces": [[["I think I mentioned this before somewhere.", true]]]}],
      replacedBy: [],
      rows: [
        {"type": "diff", "label": "Your words", "parts": [["fold", "Do not sign up for anything that costs money without asking me, not even a free trial that needs a card. I had one of those last year and it ran for months before I noticed it on the statement. Free things are fine as long as they stay free and you", 52], ["same", " tell me which ones you used."], ["del", " I think I mentioned this before somewhere."], ["same", " If something was free and starts"], ["fold", " costing, stop using it the same day and tell me, at most one message about it. Never put my card anywhere.", 21]]},
      ],
      full: [
        {"title": "D-018 now", "text": "### D-018 Nothing that costs money\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Do not sign up for anything that costs money without asking me, not even a free trial that needs a card. I had one of those last year and it ran for months before I noticed it on the statement. Free things are fine as long as they stay free and you tell me which ones you used. I think I mentioned this before somewhere. If something was free and starts costing, stop using it the same day and tell me, at most one message about it. Never put my card anywhere.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
        {"title": "D-018 after approval", "text": "### D-018 Nothing that costs money\n- **Type:** owner\n- **Date:** 2026-12-12\n- **Owner's words:** \"Do not sign up for anything that costs money without asking me, not even a free trial that needs a card. I had one of those last year and it ran for months before I noticed it on the statement. Free things are fine as long as they stay free and you tell me which ones you used. If something was free and starts costing, stop using it the same day and tell me, at most one message about it. Never put my card anywhere.\"\n- **Source:** Said in Garden planner\n- **Status:** active"},
      ],
      saved: 43,
      globalNote: "It applies to every project.",
      staleWhy: null,
    } },
];
