'use strict';
const $ = selector => document.querySelector(selector);
const $$ = selector => [...document.querySelectorAll(selector)];
const format = new Intl.NumberFormat('en-US');
const compact = new Intl.NumberFormat('en-US', {notation: 'compact', maximumFractionDigits: 1});
const dateFormat = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC'});
const shortDate = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', timeZone: 'UTC'});
const DAY = 86400000;
const query = new URLSearchParams(location.search);
const demo = query.get('demo') === '1';
if (demo) document.body.dataset.demo = 'true';

const PERIODS = [1, 2, 3, 5, 6, 7, 10, 14, 21, 30, 45, 60];
/* 'Today' is under a day old; each other chip includes everything newer than it. */
const RELEASED = [['any', 'Any time'], ['0', 'Today'], ['1', '1 day'], ['2', '2 days'], ['3', '3 days'], ['7', '7 days'],
  ['14', '14 days'], ['30', '1 month'], ['60', '2 months'], ['90', '3 months'], ['180', '6 months'], ['365', '1 year'],
  ['older', 'Over 1 year']];
const CHARTS = [['up-and-coming', 'Up-and-Coming'], ['top-trending', 'Top Trending'], ['top-revisited', 'Top Revisited'],
  ['top-earning', 'Top Earning'], ['top-rated', 'Top Rated'], ['fun-with-friends', 'Fun with Friends']];
const PLAYER_STEPS = [50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000, 50000, 100000];
/* Signals the backtest supports. Everything else in the lab is shown, not scored. */
const IN_SCORE = new Set(['5+ rising days', '3-4 rising days']);
const SELECTS = {
  updated: ['#updated-within', [['any', 'Any time'], ['1', 'Past day'], ['3', 'Past 3 days'], ['7', 'Past week'], ['30', 'Past month'], ['stale', 'Not in 3 months']]],
  score: ['#min-score', [[0, 'Any'], [15, '15+ watch'], [40, '40+ building'], [70, '70+ hot']]],
  streak: ['#min-streak', [[0, 'Any'], [2, '2+'], [3, '3+'], [4, '4+'], [5, '5+'], [6, '6+'], [7, '7+']]],
  growth: ['#min-growth', [[-Infinity, 'Any'], [0, 'Rising'], [25, '+25%'], [50, '+50%'], [100, '2× (+100%)'], [200, '3× (+200%)'], [400, '5× (+400%)']]],
  limit: ['#limit', [[50, 'Top 50'], [100, 'Top 100'], [250, 'Top 250'], [100000, 'All']]],
};
const DEFAULTS = {view: 'watchlist', lens: 'fresh', period: 7, released: 'any', updated: 'any', min: 0, max: 0, genre: '', family: '', chart: '',
  score: 0, streak: 0, growth: -Infinity, limit: 100, q: '', spikes: true, starred: false, frozen: false};
const VIEWS = ['watchlist', 'trends', 'picks'];
/* Early picks: the hand-checked calls in display order, the day-two gates in plain words, and the
   Fortnite status the checker gave each idea. */
const CALL_GROUPS = [['port', 'Port this week'], ['port_if_cheap', 'Port if cheap'], ['decide', 'Decide tomorrow'], ['watch', 'Watch'], ['rejected', 'Rejected']];
const GATES = {passed: 'Passed', waiting: 'Waiting for day 2', small_doubled: 'Small, doubled', small: 'Small', thin: 'Too few readings', unknown: 'No day 2 reading'};
/* The checker's Fortnite status: a short label for the chip and the longer meaning. */
const FORTNITE_STATUS = {OPEN: ['No copy yet', 'No Fortnite copy with players found'], WEAK: ['Weak copies', 'Fortnite copies exist, but few people play them'],
  CONTESTED: ['Copies have players', 'Fortnite copies already hold real players'], TAKEN: ['Already taken', 'A Fortnite copy already owns this idea']};
const STALE_DAYS = 2;
const PICK_ROWS = 50, CLIMB_ROWS = 25;
const TREND_STATUS = {rising: 'Rising', saturating: 'Saturating', fading: 'Fading', dead: 'Dead for new games', stable: 'Stable', too_few: 'Too few to call'};
const TREND_FILTERS = [['all', 'All'], ['rising', 'Rising'], ['saturating', 'Saturating'], ['fading', 'Fading'], ['dead', 'Avoid']];
const FRESH_DAYS = 30, FRESH_PLAYERS = 500, GAP_DAYS = 2;
const state = {...DEFAULTS};
let data, peakHistory, backtest, modelReport, sortKey = null, direction = -1, expanded = null;
// undefined until the first fetch finishes, null if trends.json is missing.
let trends, trendFilter = 'all';
// The same: undefined while loading, null if picks.json is missing.
let picks, showRejected = false, showAllCandidates = false, showAllClimbing = false;
let dateIndex = new Map();

const lenses = {
  fresh: {sort: 'players', test: g => g.released_days != null && g.released_days <= FRESH_DAYS && g.players >= FRESH_PLAYERS,
    text: () => `Games released in the past ${FRESH_DAYS} days with at least ${format.format(FRESH_PLAYERS)} players, biggest first. Released uses the platform's created date, or the first sighting on Up-and-Coming for a game created earlier. Use the Released chips to narrow it to a week.`},
  trending: {sort: 'charts.top-trending', dir: 1, test: g => g.charts?.['top-trending'] != null,
    text: () => 'Games on the platform\'s Top Trending chart, by best rank on computer or phone. A rank can be shared, because each device has its own list.'},
  radar: {sort: 'score', test: g => g.score > 0,
    text: () => 'Games with the signals that came before past blow-ups: several straight days of rising peaks, plus 3-day growth ahead of the market. One-day spikes are marked down.'},
  slow: {sort: 'streak', test: g => g.streak >= 3,
    text: () => 'Peaks rising at least 3 days in a row. This was the strongest signal in the backtest: 5 or more straight days beat any percentage sort.'},
  newest: {sort: 'released_days', dir: 1, test: g => g.released_days != null,
    text: () => `Newest first, among games that have reached the ${format.format(data.collect_floor)}-player floor. Use the Released filter to limit the range.`},
  climbers: {sort: 'period.pct', test: g => g.period != null,
    text: () => `Largest percentage gain over ${state.period} ${plural(state.period, 'day')}, comparing daily peaks.`},
  comeback: {sort: 'period.pct', test: g => g.age_days != null && g.age_days >= 180 && (g.period?.pct ?? 0) >= 25,
    text: () => `Games over 6 months old, up at least 25% in ${state.period} ${plural(state.period, 'day')}. Old games that wake up are often worth a look.`},
  update: {sort: 'period.pct', test: g => g.updated_days != null && g.updated_days <= 3 && (g.period?.pct ?? 0) > 0,
    text: () => `Updated in the past 3 days and rising over ${state.period} ${plural(state.period, 'day')}. Shows whether an update is landing.`},
  clones: {sort: 'score', test: g => g.family != null,
    text: () => 'Games in a clone wave: an idea spreading across several creators right now. A wave shows what is popular, not which game will win: being in one has shown no edge so far, so read the score.'},
  charts: {sort: 'charts.up-and-coming', dir: 1, test: g => g.charts?.['up-and-coming'] != null,
    text: () => 'Games the platform is placing on Up-and-Coming, ranked by chart position. Whether this predicts blow-ups is still being tested in the signal lab.'},
  unlisted: {sort: 'players', test: g => g.unlisted,
    text: () => 'Games found on the platform\'s own lists that the index has not listed yet. Their counts come straight from the platform, and these are often the newest games.'},
  stepups: {sort: 'step_up', test: g => g.step_up != null,
    text: () => 'Games holding at least 3 times last week\'s level for two days. In a young game this can mark clearing the platform\'s under-16 evaluation, but the platform does not publish that, so it is a guess. Updates and events cause jumps too.'},
  model: {sort: 'chance_double', test: g => g.chance_double != null,
    text: () => 'Experimental. A trained model\'s chance of a game doubling to a new record within 14 days. It has not clearly beaten the score yet, so it runs alongside it and is graded below.'},
  sustained: {sort: '6.pct', window: '6', test: g => g.sustained && g.windows['6'] != null,
    text: () => 'Positive growth in every available window, ranked by 6-hour percentage gain.'},
  absolute: {sort: '6.delta', window: '6', test: g => g.windows['6'] != null,
    text: () => 'The largest net player gains over the past 6 hours.'},
  momentum: {sort: '1.pct', window: '1', test: g => g.windows['1'] != null,
    text: () => 'The fastest percentage growth over the past hour.'},
  entrants: {sort: 'players', test: g => g.new_entrant,
    text: () => 'First observed or seen below 1,000 players within the past 24 hours. Ranked by current players.'},
  latest: {sort: 'last.pct', test: () => true,
    text: () => 'Player change since the previous completed collection, ranked by percentage gain.'},
};

const plural = (count, word) => `${word}${count === 1 ? '' : 's'}`;
const signed = (n, percentage = false) => `${n > 0 ? '+' : ''}${percentage ? (Math.abs(n) >= 1000 ? format.format(Math.round(n)) + '%' : n.toFixed(1) + '%') : format.format(n)}`;
const utcDate = stamp => dateFormat.format(new Date(stamp));
function ageText(days) {
  if (days == null) return '—';
  if (days < 1) return 'Today';
  if (days < 60) return `${days}d ago`;
  if (days < 730) return `${Math.round(days / 30.4)}mo ago`;
  return `${(days / 365).toFixed(1).replace('.0', '')}y ago`;
}
function element(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}
function storageGet(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
function storageSet(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch {}
}

/* A saved list is read back as a list only: anything else (a hand edit, an old format) counts as
   empty rather than stopping the page. */
const storedList = key => { const saved = storageGet(key, []); return Array.isArray(saved) ? saved : []; };
const stars = new Set(storedList('stars'));
/* Games the reader ticked to hide. They leave the game tables (the Watchlist and both Early picks
   tables) until Show hidden is on. Kept in this browser only, like stars; the demo keeps its own
   list so its fictional ids never count on the real site. */
const HIDDEN_KEY = demo ? 'hidden-games-demo' : 'hidden-games';
const hidden = new Set(storedList(HIDDEN_KEY).map(String));
let showHidden = false;
const isHidden = id => hidden.has(String(id));
const HIDE_TIP = 'Hide this game from the game tables. Saved in this browser only.';
function hideCell(id, name) {
  const td = element('td', 'hide-col');
  const label = element('label', 'hide-label');
  const box = element('input');
  box.type = 'checkbox';
  box.checked = isHidden(id);
  box.dataset.hideId = String(id);
  box.setAttribute('aria-label', `Hide ${name || 'this game'}`);
  label.title = box.checked ? 'Hidden. Untick to show this game again. Saved in this browser only.' : HIDE_TIP;
  box.addEventListener('change', () => setHidden(id, box.checked, td.closest('[data-hide-scope]')));
  label.append(box);
  td.append(label);
  // The box sits inside clickable rows: a click on it must not open the row's details.
  td.addEventListener('click', event => event.stopPropagation());
  return td;
}
function setHidden(id, on, scope) {
  // Keyboard focus stays on this box if its row stays, else moves to the next row's box (or the
  // one before), else to Show hidden, so keyboard users are not sent back to the top.
  const boxes = scope ? [...scope.querySelectorAll('[data-hide-id]')] : [];
  const at = boxes.findIndex(input => input.dataset.hideId === String(id));
  const near = [boxes[at], boxes[at + 1], boxes[at - 1]].filter(Boolean).map(input => input.dataset.hideId);
  if (on) hidden.add(String(id)); else hidden.delete(String(id));
  storageSet(HIDDEN_KEY, [...hidden]);
  refreshAll();
  if (!scope) return;
  const after = [...scope.querySelectorAll('[data-hide-id]')];
  const target = near.map(hideId => after.find(input => input.dataset.hideId === hideId)).find(Boolean)
    ?? scope.closest('.view')?.querySelector('.hidden-controls:not([hidden]) .show-hidden');
  target?.focus();
}
function refreshAll() {
  if (data) render();
  renderPicks();
  renderHiddenControls();
}
/* Hidden games the site still lists. An id saved for a game no longer tracked is kept, in case it
   returns, but not counted. */
function hiddenCount() {
  const ids = new Set([...(data?.games ?? []), ...(Array.isArray(picks?.checked) ? picks.checked : []),
    ...(Array.isArray(picks?.climbing) ? picks.climbing : []), ...(Array.isArray(picks?.candidates) ? picks.candidates : [])].map(game => String(game.game_id)));
  return [...hidden].filter(id => ids.has(id)).length;
}
function renderHiddenControls() {
  const count = hiddenCount();
  $$('.hidden-controls').forEach(box => {
    box.hidden = !count && !showHidden;
    box.querySelector('.hidden-count').textContent = `${format.format(count)} hidden`;
    const toggle = box.querySelector('.show-hidden');
    toggle.checked = showHidden;
    box.querySelector('.unhide-all').disabled = !hidden.size;
  });
}
const metricCell = key => ({
  render(td, game) {
    const metric = key === 'last' ? game.since_last : game.windows[key];
    if (!metric) {
      td.append(element('span', 'muted', key === 'last' ? '—' : data.window_coverage?.[key]?.reason === 'not_enough_history' ? 'Warming up' : 'No sample'));
      td.title = key === 'last' ? 'Game not in the previous collection' : 'No snapshot near that time. Collection has overnight gaps.';
      return;
    }
    td.className = tone(metric.delta);
    td.append(element('span', 'delta', signed(metric.delta)), element('span', 'pct', signed(metric.pct, true)));
    if (key !== 'last' && metric.approximate) td.append(element('small', 'interval', `≈ ${metric.elapsed_hours}h actual`));
    td.title = `Compared with ${new Date(metric.baseline_at).toLocaleString()} · ${format.format(metric.baseline_players)} players`;
  },
});
const tone = n => n > 0 ? 'positive' : n < 0 ? 'negative' : 'muted';
const chartRank = (game, chart) => game.charts?.[chart] != null ? `#${game.charts[chart]}` : '—';
const percentCell = key => ({render(td, game) { const n = game[key]; if (n == null) { td.append(element('span', 'muted', '—')); return; } td.className = tone(n); td.append(element('span', 'delta', signed(n, true))); }});
const textCell = fn => ({render(td, game) { const text = fn(game); td.append(element('span', text === '—' ? 'muted' : '', text)); }});
const columns = [
  {id: 'score', label: 'SCORE', sort: 'score', on: true, render: scoreCell},
  {id: 'released', label: 'RELEASED', sort: 'released_days', first: 1, on: true, title: 'The platform\'s created date, or the first sighting on Up-and-Coming for a game created earlier, since some games launch long after they are created.',
    render(td, g) {
      const days = g.released_days;
      td.append(element('span', days == null ? 'muted' : '', `${g.launch_estimated ? '~' : ''}${ageText(days)}`));
      td.title = days == null ? 'Release date not fetched yet' : [g.created && `Created ${utcDate(g.created)}`, g.launch_estimated && `First seen on Up-and-Coming ${utcDate(g.first_up_and_coming)}. The platform limits that chart to games published in the past 28 days, so it launched no earlier than ${utcDate(new Date(Date.parse(g.first_up_and_coming) - 28 * DAY))}`].filter(Boolean).join(' · ');
    }},
  {id: 'players', label: 'PLAYING NOW', sort: 'players', on: true, render(td, g) { td.classList.add('number'); td.append(format.format(g.players)); }},
  {id: 'minutes', label: 'MIN/VISIT ≈', sort: 'minutes_per_visit', on: true, title: 'About how many minutes a player stays each time they open the game, over the past week. Estimated from player counts and visits, and time spent idle counts too, so use it to compare games. Blank until a game has two days of visits.', ...textCell(g => g.minutes_per_visit == null ? '—' : g.minutes_per_visit.toFixed(1))},
  {id: 'spark', label: '30-DAY PEAKS', on: true, render: sparkCell},
  {id: 'period', on: true, dynamic: true, sort: 'period.pct', sub: 'period.delta', render: periodCell},
  {id: 'market', label: 'VS MARKET', sort: 'period.vsMarket', on: true, title: 'Change over the selected period after removing the median game\'s move, which cancels weekends and holidays.',
    render(td, g) { if (!g.period) return td.append(element('span', 'muted', '—')); td.className = tone(g.period.vsMarket); td.append(element('span', 'delta', `${g.period.bound ? '≥ ' : ''}${signed(g.period.vsMarket, true)}`)); }},
  {id: 'streak', label: 'RISING DAYS', sort: 'streak', on: true, title: 'Consecutive days the 3-day peak level rose. Capped at 10.',
    render(td, g) { td.append(element('span', g.streak >= 5 ? 'delta positive' : g.streak ? 'delta' : 'muted', g.streak ?? '—')); }},
  {id: 'chance', label: 'MODEL CHANCE', sort: 'chance_double', title: 'Experimental. Chance of doubling to a new record within 14 days, from the trained model. Updated daily.', ...textCell(g => g.chance_double == null ? '—' : `${g.chance_double.toFixed(0)}%`)},
  {id: 'chance3', label: 'MODEL 3×', sort: 'chance_triple', title: 'Experimental. Chance of tripling to a new record within 14 days.', ...textCell(g => g.chance_triple == null ? '—' : `${g.chance_triple.toFixed(0)}%`)},
  {id: 'stepup', label: 'STEP-UP', sort: 'step_up', title: 'How many times higher the last two days sit than the week before. Blank under 3×.', ...textCell(g => g.step_up == null ? '—' : `${g.step_up}×`)},
  {id: 'source', label: 'COUNT FROM', sort: 'unlisted', title: 'Direct means the index has not listed this game yet, so its count is read straight from the platform.', ...textCell(g => g.unlisted ? 'Direct' : 'Index')},
  {id: 'publicby', label: 'PUBLIC BY', sort: 'public_by', title: 'The latest date the game can have gone public, from its first sighting. The platform does not publish a launch date. Tracking began Sep 10, 2026 and list scanning Nov 7, 2026, so earlier launches show those dates.', ...textCell(g => g.public_by ? shortDate.format(new Date(g.public_by)) : '—')},
  {id: 'maturity', label: 'MATURITY', sort: 'maturity', first: 1, title: 'The platform\'s content label, logged when it changes. It does not show whether a game has cleared the under-16 evaluation.', ...textCell(g => g.maturity ?? '—')},
  {id: 'last', label: 'LAST RUN', sort: 'last.delta', sub: 'last.pct', ...metricCell('last')},
  {id: 'h1', label: '1H', sort: '1.delta', sub: '1.pct', ...metricCell('1')},
  {id: 'h6', label: '6H', sort: '6.delta', sub: '6.pct', ...metricCell('6')},
  {id: 'h24', label: '24H', sort: '24.delta', sub: '24.pct', on: true, ...metricCell('24')},
  {id: 'peak', label: '24H PEAK', sort: 'peak_24h', ...textCell(g => g.peak_24h == null ? '—' : format.format(g.peak_24h))},
  {id: 'wave', label: 'CLONE WAVE', sort: 'family', first: 1, ...textCell(g => g.family ? `${g.family} (${g.family_role})` : '—')},
  {id: 'upcoming', label: 'UP-AND-COMING', sort: 'charts.up-and-coming', first: 1, ...textCell(g => chartRank(g, 'up-and-coming'))},
  {id: 'upcomingdays', label: 'DAYS ON CHART', sort: 'up_and_coming_days', title: 'Days on Up-and-Coming in the past 8 days.', ...textCell(g => g.up_and_coming_days ? String(g.up_and_coming_days) : '—')},
  {id: 'trending', label: 'TOP TRENDING', sort: 'charts.top-trending', first: 1, ...textCell(g => chartRank(g, 'top-trending'))},
  {id: 'revisited', label: 'TOP REVISITED', sort: 'charts.top-revisited', first: 1, title: 'The platform\'s own chart of games players return to, which is a retention signal.', ...textCell(g => chartRank(g, 'top-revisited'))},
  {id: 'earning', label: 'TOP EARNING', sort: 'charts.top-earning', first: 1, ...textCell(g => chartRank(g, 'top-earning'))},
  {id: 'newplayers', label: 'NEW PLAYERS/DAY ≈', sort: 'new_players', title: 'Daily awards of the game\'s most-earned badge. Many games award one on first join, so this roughly tracks new players.', ...textCell(g => g.new_players == null ? '—' : compact.format(g.new_players))},
  {id: 'newchange', label: 'NEW PLAYERS Δ', sort: 'new_players_change_pct', title: 'Change in that badge count over the past week.', ...percentCell('new_players_change_pct')},
  {id: 'visitsaccel', label: 'VISITS ACCEL', sort: 'visits_accel_pct', title: 'Visits per day in the newer half of the past week against the older half.', ...percentCell('visits_accel_pct')},
  {id: 'favrate', label: 'FAVS/1K VISITS', sort: 'favorites_per_1k', title: 'Favorites per 1,000 visits. High values mean visitors want to come back.', ...textCell(g => g.favorites_per_1k == null ? '—' : g.favorites_per_1k.toFixed(1))},
  {id: 'likechange', label: 'LIKES Δ', sort: 'like_change', title: 'Change in like percentage over the past week, in points.', ...textCell(g => g.like_change == null ? '—' : `${g.like_change > 0 ? '+' : ''}${g.like_change.toFixed(1)}`)},
  {id: 'updates', label: 'UPDATES/30D', sort: 'updates_30d', title: 'Times the game was published in the past 30 days.', ...textCell(g => g.updates_30d ? String(g.updates_30d) : '—')},
  {id: 'sinceupdate', label: 'SINCE UPDATE', sort: 'since_update_pct', title: 'Change in level since the day before the latest update, within 30 days.', ...percentCell('since_update_pct')},
  {id: 'group', label: 'GROUP MEMBERS', sort: 'group_members', ...textCell(g => g.group_members == null ? '—' : compact.format(g.group_members))},
  {id: 'groupchange', label: 'GROUP Δ', sort: 'group_change_pct', title: 'Change in group members over the past week.', ...percentCell('group_change_pct')},
  {id: 'below', label: 'BELOW RECORD', sort: 'below_tracked_peak_pct', first: 1, title: 'How far the current count sits below the highest daily peak on record.', ...textCell(g => g.below_tracked_peak_pct == null ? '—' : `${g.below_tracked_peak_pct.toFixed(0)}%`)},
  {id: 'tracked', label: 'FIRST SEEN', sort: 'tracked_days', first: 1, title: 'When this tracker first stored the game. Tracking began Sep 10, 2026, and the floor was 500 until Nov 2026. Useful when an old experience launches as a new game.', ...textCell(g => ageText(g.tracked_days))},
  {id: 'updated', label: 'UPDATED', sort: 'updated_days', first: 1, ...textCell(g => ageText(g.updated_days))},
  {id: 'genre', label: 'GENRE', sort: 'genre', first: 1, ...textCell(g => g.subgenre || g.genre || '—')},
  {id: 'visits', label: 'VISITS/DAY', sort: 'visits_per_day', ...textCell(g => g.visits_per_day == null ? '—' : compact.format(g.visits_per_day))},
  {id: 'likes', label: 'LIKES', sort: 'like_pct', ...textCell(g => g.like_pct == null ? '—' : `${g.like_pct.toFixed(0)}%`)},
  {id: 'favorites', label: 'FAVORITES', sort: 'favorites', ...textCell(g => g.favorites == null ? '—' : compact.format(g.favorites))},
  {id: 'total', label: 'TOTAL VISITS', sort: 'visits', ...textCell(g => g.visits == null ? '—' : compact.format(g.visits))},
];
const visible = new Set(storageGet('columns', null) ?? columns.filter(c => c.on).map(c => c.id));
// A saved column choice predates minutes per visit joining the standard set, so it is added once. Unticking it then sticks.
if (!storageGet('columns-minutes', false)) {
  visible.add('minutes');
  if (storageGet('columns', null)) storageSet('columns', [...visible]);
  storageSet('columns-minutes', true);
}
const tierOf = score => score >= 70 ? 'Hot' : score >= 40 ? 'Building' : score >= 15 ? 'Watch' : '';

function theme() {
  try { const saved = localStorage.getItem('theme'); if (['light', 'dark'].includes(saved)) document.documentElement.dataset.theme = saved; } catch {}
  $('#theme').addEventListener('click', () => {
    const isDark = document.documentElement.dataset.theme ? document.documentElement.dataset.theme === 'dark' : matchMedia('(prefers-color-scheme: dark)').matches;
    const next = isDark ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    try { localStorage.setItem('theme', next); } catch {}
  });
}

/* Daily peaks allow any window. Each past day is matched by the midpoint of the rolling 24 hours. */
function periodChange(game, days) {
  const peaks = peakHistory?.games?.[game.game_id];
  if (!peaks || !data.latest_snapshot) return null;
  const now = peaks[peaks.length - 1];
  const target = new Date(Date.parse(data.latest_snapshot) - DAY / 2 - days * DAY).toISOString().slice(0, 10);
  const index = dateIndex.get(target);
  if (index == null || now == null) return null;
  // A late find's absence means nobody was looking, not that it was under the floor, so its
  // change is measured from its first reading instead, and labelled that way.
  if (peaks[index] == null && game.known_from && target < game.known_from) {
    const first = peaks.findIndex(v => v != null);
    if (first < 0 || first >= peaks.length - 1) return null;
    return change(peaks, first, now, false, peakHistory.dates[first] ?? target, true);
  }
  // A game only the platform reports can miss a day because a read was rate-limited, so a gap after
  // its first reading means unknown: use the nearest earlier reading, not the floor.
  // Only a short gap: a longer one means it really was under the young floor or not watched.
  if (peaks[index] == null && game.unlisted) {
    let earlier = index;
    while (earlier >= 0 && index - earlier <= GAP_DAYS && peaks[earlier] == null) earlier--;
    if (earlier >= 0 && index - earlier <= GAP_DAYS && peaks[earlier] != null) return change(peaks, earlier, now, false, peakHistory.dates[earlier] ?? target, false);
    return null;
  }
  return change(peaks, index, now, peaks[index] == null, target, false);
}
function change(peaks, index, now, bound, date, sinceFound) {
  const base = bound ? (peakHistory.floors?.[index] ?? peakHistory.floor) : peaks[index];
  const market = Math.exp(peakHistory.market[peakHistory.market.length - 1] - peakHistory.market[index]);
  const pct = (now - base) / base * 100;
  return {now, base, bound, date, sinceFound, delta: now - base, pct: bound ? Math.max(pct, 0) : pct, vsMarket: (now / base / market - 1) * 100};
}
function value(game, key) {
  if (!key.includes('.')) return game[key] ?? null;
  const [scope, field] = key.split('.');
  if (scope === 'charts') return game.charts?.[field] ?? null;
  if (scope === 'period') return game.period?.[field] ?? null;
  return (scope === 'last' ? game.since_last : game.windows?.[scope])?.[field] ?? null;
}
function compare(a, b) {
  const key = sortKey ?? lenses[state.lens].sort;
  const av = value(a, key), bv = value(b, key);
  if (av == null && bv == null) return b.players - a.players;
  if (av == null) return 1;
  if (bv == null) return -1;
  const result = typeof av === 'string' ? av.localeCompare(bv) : av - bv;
  return result * sortDirection() || (b.period?.pct ?? 0) - (a.period?.pct ?? 0) || b.players - a.players || a.game_id.localeCompare(b.game_id);
}
const sortDirection = () => sortKey ? direction : lenses[state.lens].dir ?? -1;

function matches(game, withHidden = showHidden) {
  if (!withHidden && isHidden(game.game_id)) return false;
  if (game.frozen && !state.frozen) return false;
  const age = game.released_days;
  if (state.released === 'older' && !(age != null && age > 365)) return false;
  if (!['any', 'older'].includes(state.released) && !(age != null && age <= Number(state.released))) return false;
  const updated = game.updated_days;
  if (state.updated === 'stale' && !(updated != null && updated > 90)) return false;
  if (!['any', 'stale'].includes(state.updated) && !(updated != null && updated <= Number(state.updated))) return false;
  if (game.players < state.min || (state.max && game.players > state.max)) return false;
  if (state.genre && game.genre !== state.genre) return false;
  if (state.family && game.family !== state.family) return false;
  if (state.chart && game.charts?.[state.chart] == null) return false;
  if ((game.score ?? 0) < state.score || (game.streak ?? 0) < state.streak) return false;
  if (state.growth > -Infinity && !(game.period && game.period.pct >= state.growth)) return false;
  if (!state.spikes && game.spike) return false;
  if (state.starred && !stars.has(game.game_id)) return false;
  const term = state.q.trim().toLocaleLowerCase();
  return !term || game.name.toLocaleLowerCase().includes(term) || (game.creator ?? '').toLocaleLowerCase().includes(term);
}
function selection() {
  const lens = lenses[state.lens];
  const pending = Boolean(lens.window) && !data.games.some(g => g.windows[lens.window] != null);
  // A name search looks through every game, so a game outside this view is still found.
  const searching = Boolean(state.q.trim());
  const pool = pending || searching ? data.games : data.games.filter(lens.test);
  const rows = pool.filter(game => matches(game)).sort(compare);
  // Hidden games that would be shown with Show hidden on, so an empty table can say why.
  const hiddenMatches = showHidden ? 0 : pool.filter(game => isHidden(game.game_id) && matches(game, true)).length;
  return {rows, pending, hiddenMatches};
}

function scoreCell(td, game) {
  if (game.score == null) return td.append(element('span', 'muted', '—'));
  const tier = tierOf(game.score);
  td.append(element('span', `score ${tier.toLowerCase()}`, game.score));
  if (tier) td.append(element('small', 'interval', tier));
  td.title = reasons(game).map(r => r.text).join(' · ') || 'No breakout signal yet';
}
function sparkCell(td, game) {
  const peaks = (peakHistory?.games?.[game.game_id] ?? []).slice(-31);
  const known = peaks.filter(v => v != null);
  if (known.length < 2) return td.append(element('span', 'muted', '—'));
  td.title = `Daily peak, past ${peaks.length - 1} days: low ${format.format(Math.min(...known))}, high ${format.format(Math.max(...known))}`;
  td.append(sparkLine(peaks, 104, 30));
}
/* A small unlabelled line, green when the last value is at least the first. A null breaks the line. */
function sparkLine(values, width, height) {
  const known = values.filter(v => v != null);
  const low = Math.min(...known), high = Math.max(...known), pad = 3;
  const x = i => (values.length > 1 ? i / (values.length - 1) : 0) * (width - pad * 2) + pad;
  const y = v => height - pad - (high === low ? .5 : (v - low) / (high - low)) * (height - pad * 2);
  let path = '', open = false;
  values.forEach((v, i) => { if (v == null) { open = false; return; } path += `${open ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`; open = true; });
  const rising = known[known.length - 1] >= known[0];
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('class', `spark ${rising ? 'up' : 'down'}`);
  svg.setAttribute('aria-hidden', 'true');
  const line = document.createElementNS('http://www.w3.org/2000/svg', 'path');
  line.setAttribute('d', path);
  svg.append(line);
  return svg;
}
function periodCell(td, game) {
  const p = game.period;
  if (!p) {
    td.append(element('span', 'muted', 'No data'));
    td.title = game.known_from ? `First found ${dateFormat.format(new Date(game.known_from))}, so there is nothing to compare with` : peakHistory ? 'History does not reach that far back' : 'History file unavailable';
    return;
  }
  const mark = p.bound ? '≥ ' : '';
  td.className = tone(p.delta);
  td.append(element('span', 'delta', `${mark}${signed(p.delta)}`), element('span', 'pct', `${mark}${signed(p.pct, true)}`));
  td.append(element('small', 'interval', p.sinceFound ? `since found ${shortDate.format(new Date(p.date))}` : p.bound ? `from under ${format.format(p.base)}` : `from ${format.format(p.base)}`));
  td.title = `24-hour peak of ${format.format(p.now)} compared with the peak on ${dateFormat.format(new Date(p.date))}`;
}
function reasons(game) {
  const list = [];
  if (game.streak >= 5) list.push({text: `Peaks up ${game.streak} days straight, the strongest signal in the backtest`, good: true});
  else if (game.streak >= 3) list.push({text: `Peaks up ${game.streak} days straight`, good: true});
  if (game.vs_market_3 != null && game.vs_market_3 > 0.1) list.push({text: `${signed((Math.exp(game.vs_market_3) - 1) * 100, true)} against the market over 3 days`, good: true});
  if (game.spike) list.push({text: 'Single-day spike: recent peak is far above its usual level, and these often fade', good: false});
  if (game.unlisted) list.push({text: 'Not in the index yet, so found through the platform\'s own lists', good: true});
  if (game.step_up != null) list.push({text: `Holding ${game.step_up}× last week's level for two days${game.age_days != null && game.age_days <= 120 ? ', which in a young game can mean it just reached a wider audience' : ''}`, good: true});
  if (game.chance_double != null && game.chance_double >= 15) list.push({text: `The experimental model gives ${game.chance_double.toFixed(0)}% to double to a new record within 14 days`, good: true});
  if (game.age_days != null && game.age_days >= 14 && game.age_days <= 30) list.push({text: `In the launch window: created ${game.age_days} days ago, the age that doubled most often`, good: true});
  else if (game.age_days != null && game.age_days > 60 && game.age_days <= 180) list.push({text: `Created ${game.age_days} days ago: games this age did worse than average`, good: false});
  else if (game.age_days != null && game.age_days < 14) list.push({text: `Brand new, created ${game.age_days} ${plural(game.age_days, 'day')} ago`, good: true});
  if (game.family) list.push({text: game.family_role === 'leader' ? `Leads the "${game.family}" clone wave` : `Part of the "${game.family}" clone wave, which has shown no edge by itself`, good: game.family_role === 'leader'});
  if (game.charts?.['up-and-coming'] != null) list.push({text: `#${game.charts['up-and-coming']} on Up-and-Coming${game.up_and_coming_days > 1 ? ` for ${game.up_and_coming_days} days` : ''}`, good: true});
  if (game.charts?.['top-revisited'] != null) list.push({text: `#${game.charts['top-revisited']} on Top Revisited, so players are returning`, good: true});
  if (game.new_players_change_pct >= 50) list.push({text: `New-player badge awards up ${game.new_players_change_pct.toFixed(0)}% this week`, good: true});
  if (game.visits_accel_pct >= 30) list.push({text: `Visits per day accelerating ${game.visits_accel_pct.toFixed(0)}%`, good: true});
  if (game.updated_days != null && game.updated_days <= 3) list.push({text: `Updated ${game.updated_days ? `${game.updated_days} ${plural(game.updated_days, 'day')} ago` : 'today'}`, good: true});
  if (game.below_tracked_peak_pct > 50) list.push({text: `${game.below_tracked_peak_pct.toFixed(0)}% below its record peak of ${format.format(game.tracked_peak)}`, good: false});
  return list;
}

function headers() {
  const row = $('#headers');
  row.replaceChildren();
  row.append(hideHeader());
  const rank = element('th', 'rank', '#'); rank.scope = 'col'; row.append(rank);
  const title = element('th', 'title-col'); title.scope = 'col'; title.append(sortButton('GAME', 'name', 1)); row.append(title);
  columns.filter(c => visible.has(c.id)).forEach(column => {
    const th = element('th'); th.scope = 'col';
    const label = column.dynamic ? `${state.period}-DAY CHANGE` : column.label;
    if (column.title) th.title = column.title;
    if (column.sort) {
      th.append(sortButton(label, column.sub && !column.dynamic ? column.sub : column.sort, column.first ?? -1));
      if (column.sub) { const sub = sortButton(column.dynamic ? 'PLAYERS Δ' : 'BY PLAYERS Δ', column.dynamic ? column.sub : column.sort, -1); sub.classList.add('subsort'); th.append(sub); }
    } else th.append(label);
    row.append(th);
  });
  const active = sortKey ?? lenses[state.lens].sort;
  $$('[data-sort]').forEach(button => {
    const on = button.dataset.sort === active;
    button.classList.toggle('selected', on);
    if (on) button.closest('th').setAttribute('aria-sort', sortDirection() === 1 ? 'ascending' : 'descending');
  });
}
function sortButton(label, key, first) {
  const button = element('button', '', `${label} ↕`);
  button.dataset.sort = key;
  button.addEventListener('click', () => {
    direction = (sortKey ?? lenses[state.lens].sort) === key ? -sortDirection() : first;
    sortKey = key;
    render();
  });
  return button;
}
function hideHeader() {
  const th = element('th', 'hide-col', 'HIDE');
  th.scope = 'col';
  th.title = 'Tick a game to hide it from the game tables. Saved in this browser only.';
  return th;
}
function gameRow(game, index, pending, span) {
  const tr = element('tr', `game-row${isHidden(game.game_id) ? ' is-hidden' : ''}`);
  tr.append(hideCell(game.game_id, game.name));
  const rankCell = element('td', 'rank');
  const star = element('button', `star${stars.has(game.game_id) ? ' on' : ''}`, stars.has(game.game_id) ? '★' : '☆');
  star.setAttribute('aria-label', `Star ${game.name}`);
  star.setAttribute('aria-pressed', String(stars.has(game.game_id)));
  star.addEventListener('click', event => {
    event.stopPropagation();
    if (stars.has(game.game_id)) stars.delete(game.game_id); else stars.add(game.game_id);
    storageSet('stars', [...stars]);
    render();
  });
  rankCell.append(star, element('span', 'rank-number', pending ? '—' : String(index + 1)));
  const nameCell = element('td', 'title-col');
  const wrapper = element('div', 'game');
  const icon = element('img', 'icon');
  icon.alt = ''; icon.loading = 'lazy'; icon.referrerPolicy = 'no-referrer';
  try { const url = new URL(game.icon_url); if (url.protocol === 'https:') icon.src = url.href; } catch {}
  icon.addEventListener('error', () => { icon.removeAttribute('src'); icon.style.visibility = 'hidden'; }, {once: true});
  const info = element('div', 'game-info');
  const link = element('a', '', game.name);
  link.href = `https://www.roblox.com/games/${encodeURIComponent(game.game_id)}`;
  link.target = '_blank'; link.rel = 'noopener noreferrer'; link.title = game.name;
  link.addEventListener('click', event => event.stopPropagation());
  info.append(link);
  const badges = element('div', 'badges');
  if (game.genre) badges.append(element('span', 'tag', game.genre));
  if (game.unlisted) { const badge = element('span', 'badge chart', 'NOT IN INDEX'); badge.title = 'Found on the platform\'s own lists. Its count comes directly from the platform.'; badges.append(badge); }
  if (game.step_up != null) { const badge = element('span', 'badge rising', `STEP-UP ${game.step_up}×`); badge.title = 'Holding well above last week\'s level for two days'; badges.append(badge); }
  if (game.charts?.['up-and-coming'] != null) { const badge = element('span', 'badge chart', `UP-AND-COMING #${game.charts['up-and-coming']}`); badges.append(badge); }
  if (game.family) { const badge = element('span', 'badge', game.family_role === 'leader' ? 'WAVE LEADER' : 'CLONE WAVE'); badge.title = `"${game.family}" wave`; badges.append(badge); }
  if (game.sustained) { const badge = element('span', 'badge rising', '↗ SUSTAINED'); badge.title = `Positive across ${game.available_windows} available comparison windows`; badges.append(badge); }
  if (game.released_days != null && game.released_days <= 7) { const badge = element('span', 'badge rising', `NEW · ${game.launch_estimated ? '~' : ''}${game.released_days}D`); badge.title = game.launch_estimated ? 'First seen on Up-and-Coming in the past week, which suggests a recent launch' : 'Created in the past week'; badges.append(badge); }
  if (game.charts?.['top-trending'] != null) { const badge = element('span', 'badge chart', `TOP TRENDING #${game.charts['top-trending']}`); badges.append(badge); }
  if (game.in_latest === false) { const badge = element('span', 'badge warn', 'NOT IN LAST RUN'); badge.title = `The platform did not report this game in the newest run, often because of a rate limit. Showing its reading from ${new Date(game.last_seen_at).toLocaleString()}.`; badges.append(badge); }
  if (game.frozen) { const badge = element('span', 'badge warn', 'FROZEN COUNT'); badge.title = 'The same count for days, which usually means the game was taken down.'; badges.append(badge); }
  if (game.new_entrant && !(game.released_days != null && game.released_days <= 7)) { const badge = element('span', 'badge', 'NEW'); badge.title = game.crossed_floor ? 'Observed below 1,000 players in the last 24 hours' : 'First observed by this tracker within 24 hours'; badges.append(badge); }
  if (game.spike) { const badge = element('span', 'badge warn', 'SPIKE'); badge.title = 'A recent peak is far above its usual level'; badges.append(badge); }
  info.append(badges);
  const open = element('button', 'open', expanded === game.game_id ? '▾ Details' : '▸ Details');
  open.setAttribute('aria-expanded', String(expanded === game.game_id));
  info.append(open);
  wrapper.append(icon, info);
  nameCell.append(wrapper);
  tr.append(rankCell, nameCell);
  columns.filter(c => visible.has(c.id)).forEach(column => { const td = element('td'); column.render(td, game); tr.append(td); });
  tr.addEventListener('click', event => {
    if (event.target.closest('a')) return;
    expanded = expanded === game.game_id ? null : game.game_id;
    render();
  });
  const list = [tr];
  if (expanded === game.game_id) {
    const detail = element('tr', 'detail-row');
    const cell = element('td'); cell.colSpan = span;
    cell.append(detailPanel(game));
    detail.append(cell);
    list.push(detail);
  }
  return list;
}
function detailPanel(game) {
  const panel = element('div', 'detail');
  const chartBox = element('div', 'detail-chart');
  chartBox.append(element('h4', '', 'Daily peak players'));
  chartBox.append(peakChart(game));
  const side = element('div', 'detail-side');
  side.append(element('h4', '', 'Why it scores this way'));
  const list = element('ul', 'reasons');
  const found = reasons(game);
  if (!found.length) list.append(element('li', 'muted', 'No strong signal right now.'));
  found.forEach(r => list.append(element('li', r.good ? 'good' : 'caution', `${r.good ? '↗' : '!'} ${r.text}`)));
  side.append(list);
  side.append(element('h4', '', 'Change by period'));
  const grid = element('div', 'change-grid');
  [1, 3, 6, 7, 14, 30].forEach(days => {
    const change = periodChange(game, days);
    const box = element('div');
    const shown = change && !change.sinceFound ? change : null;  // Since-found figures cover a shorter span than the label.
    box.append(element('span', '', `${days}d`), element('strong', shown ? tone(shown.delta) : 'muted', shown ? `${shown.bound ? '≥ ' : ''}${signed(shown.pct, true)}` : '—'));
    grid.append(box);
  });
  side.append(grid);
  const facts = element('dl', 'facts');
  const fact = (label, text) => { if (text != null) { facts.append(element('dt', '', label), element('dd', '', text)); } };
  fact('Created', game.created && utcDate(game.created));
  fact('Updated', game.updated && utcDate(game.updated));
  fact('Public by', game.public_by && utcDate(game.public_by));
  fact('Public since', game.public_from && `Not before ${utcDate(game.public_from)}, from Up-and-Coming`);
  fact('First tracked', game.first_seen && utcDate(game.first_seen));
  fact('First on platform lists', game.first_chart && utcDate(game.first_chart));
  fact('Visits when found', game.visits_at_first != null ? format.format(game.visits_at_first) : null);
  fact('Maturity', game.maturity);
  fact('Model chance', game.chance_double != null ? `${game.chance_double.toFixed(0)}% to double, ${(game.chance_triple ?? 0).toFixed(0)}% to triple` : null);
  fact('Genre', [game.genre, game.subgenre].filter(Boolean).join(' / ') || null);
  fact('Creator', game.creator && `${game.creator}${game.verified ? ' ✓' : ''}`);
  fact('Total visits', game.visits != null ? format.format(game.visits) : null);
  fact('Visits per day', game.visits_per_day != null ? format.format(game.visits_per_day) : null);
  fact('Favorites', game.favorites != null ? format.format(game.favorites) : null);
  fact('Likes', game.like_pct != null ? `${game.like_pct}%` : null);
  fact('Clone wave', game.family && `${game.family} (${game.family_role})`);
  fact('Charts', Object.entries(game.charts ?? {}).map(([id, rank]) => `${CHARTS.find(c => c[0] === id)?.[1] ?? id} #${rank}`).join(', ') || null);
  fact('New players/day ≈', game.new_players != null ? format.format(game.new_players) : null);
  fact('Updates in 30 days', game.updates_30d || null);
  fact('Group members', game.group_members != null ? format.format(game.group_members) : null);
  fact('Record peak', game.tracked_peak != null ? format.format(game.tracked_peak) : null);
  side.append(facts);
  panel.append(chartBox, side);
  return panel;
}
function peakChart(game) {
  const peaks = peakHistory?.games?.[game.game_id];
  const known = (peaks ?? []).filter(v => v != null);
  if (known.length < 2) return element('p', 'muted', 'Not enough peakHistory to chart yet.');
  const labels = [...peakHistory.dates.slice(-(peaks.length - 1)), 'Last 24 hours'];
  const width = 620, height = 220, left = 48, right = 12, top = 12, bottom = 26;
  const high = Math.max(...known) * 1.08;
  const x = i => left + i / (peaks.length - 1) * (width - left - right);
  const y = v => height - bottom - v / high * (height - top - bottom);
  const ns = 'http://www.w3.org/2000/svg';
  const make = (tag, attrs, text) => { const el = document.createElementNS(ns, tag); Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v)); if (text != null) el.textContent = text; return el; };
  const svg = make('svg', {viewBox: `0 0 ${width} ${height}`, class: 'peak-chart', role: 'img', 'aria-label': `Daily peak players for ${game.name}, from ${format.format(Math.min(...known))} to ${format.format(Math.max(...known))}`});
  const rough = high / 4, magnitude = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].find(n => n * magnitude >= rough) * magnitude;
  for (let v = 0; v <= high; v += step) {
    svg.append(make('line', {x1: left, x2: width - right, y1: y(v), y2: y(v), class: 'grid'}));
    svg.append(make('text', {x: left - 7, y: y(v) + 3, 'text-anchor': 'end', class: 'axis'}, compact.format(v)));
  }
  const ticks = Math.min(5, peaks.length - 1);
  for (let t = 0; t < ticks; t++) {
    const i = Math.round(t * (peaks.length - 2) / Math.max(ticks - 1, 1));
    svg.append(make('text', {x: x(i), y: height - 8, 'text-anchor': t === 0 ? 'start' : t === ticks - 1 ? 'end' : 'middle', class: 'axis'}, shortDate.format(new Date(labels[i]))));
  }
  let path = '', open = false;
  peaks.forEach((v, i) => { if (v == null) { open = false; return; } path += `${open ? 'L' : 'M'}${x(i).toFixed(1)} ${y(v).toFixed(1)}`; open = true; });
  svg.append(make('path', {d: path, class: 'peak-line'}));
  const cross = make('line', {y1: top, y2: height - bottom, class: 'cross', visibility: 'hidden'});
  const dot = make('circle', {r: 4, class: 'cross-dot', visibility: 'hidden'});
  svg.append(cross, dot);
  const box = element('div', 'chart-box');
  const tip = element('div', 'chart-tip'); tip.hidden = true;
  box.append(svg, tip);
  const pick = event => {
    const rect = svg.getBoundingClientRect();
    const ratio = ((event.clientX - rect.left) / rect.width * width - left) / (width - left - right);
    const i = Math.max(0, Math.min(peaks.length - 1, Math.round(ratio * (peaks.length - 1))));
    const v = peaks[i];
    cross.setAttribute('x1', x(i)); cross.setAttribute('x2', x(i)); cross.setAttribute('visibility', 'visible');
    if (v != null) { dot.setAttribute('cx', x(i)); dot.setAttribute('cy', y(v)); }
    dot.setAttribute('visibility', v != null ? 'visible' : 'hidden');
    tip.hidden = false;
    tip.textContent = `${i === peaks.length - 1 ? labels[i] : dateFormat.format(new Date(labels[i]))}: ${v != null ? `${format.format(v)} peak` : `under ${format.format(peakHistory.floor)}`}`;
    tip.style.left = `${Math.min(x(i) / width * 100, 66)}%`;
  };
  svg.addEventListener('pointermove', pick);
  svg.addEventListener('pointerleave', () => { cross.setAttribute('visibility', 'hidden'); dot.setAttribute('visibility', 'hidden'); tip.hidden = true; });
  return box;
}

function render() {
  if (!data) return;
  data.games.forEach(game => { game.released_days = game.launch_days ?? game.age_days ?? null; game.period = periodChange(game, state.period); });
  const games = data.games;
  $$('[data-lens]').forEach(button => { const on = button.dataset.lens === state.lens; button.classList.toggle('active', on); button.setAttribute('aria-pressed', String(on)); });
  chips();
  $('#eligible').textContent = format.format(games.length);
  $('#floor').textContent = `Floor ${format.format(data.collect_floor)} · ${format.format(data.unlisted_count ?? 0)} not in the index`;
  floorControls();
  $('#watch').textContent = format.format(games.filter(g => (g.score ?? 0) >= 40).length);
  $('#fresh').textContent = format.format(games.filter(g => g.age_days != null && g.age_days <= 90).length);
  // Daily peaks outlive raw snapshots, so they are the true length of the history.
  const days = peakHistory?.dates?.length || data.history_hours / 24;
  $('#history').textContent = days >= 2 ? `${format.format(Math.round(days))} days` : `${format.format(data.history_hours)}h`;
  $('#snapshots').textContent = `Daily peaks · ${format.format(data.snapshot_count)} recent snapshots`;
  $('#lens-description').textContent = lenses[state.lens].text();
  const age = data.latest_snapshot ? (Date.now() - Date.parse(data.latest_snapshot)) / 60000 : Infinity;
  const stale = age > data.stale_minutes;
  $('#status-dot').classList.toggle('stale', stale);
  $('#freshness').textContent = demo ? 'Design preview · sample games' : !data.latest_snapshot ? 'Awaiting first collection' : stale ? 'Collection is overdue' : 'Tracking player counts';
  $('#updated').textContent = data.latest_snapshot ? `Last snapshot ${new Date(data.latest_snapshot).toLocaleString()}` : 'Snapshots every ~15 minutes';
  const {rows, pending, hiddenMatches} = selection();
  const shown = rows.slice(0, state.limit);
  $('#result-count').textContent = `${format.format(shown.length)} of ${format.format(rows.length)} games${pending ? ' · awaiting peakHistory' : ''}`;
  notices(pending);
  renderHiddenControls();
  headers();
  // The hide box, rank and game columns, then the chosen columns.
  const span = 3 + columns.filter(c => visible.has(c.id)).length;
  const tbody = $('#rows');
  tbody.replaceChildren();
  if (!shown.length) {
    const tr = element('tr');
    const td = element('td', 'empty', hiddenMatches ? `Every match is hidden. Tick "Show hidden" to see ${hiddenMatches === 1 ? 'it' : 'them'}.` : state.starred && !stars.size ? 'Nothing starred yet. Star a game to keep it here.' : state.q.trim() ? `No tracked game matches "${state.q.trim()}" with these filters. If it is new, it may not have been found yet; Reset filters to check.` : 'No games match these filters. Try a wider period or fewer filters.');
    td.colSpan = span; tr.append(td); tbody.append(tr);
  }
  shown.forEach((game, index) => tbody.append(...gameRow(game, index, pending, span)));
  genreHeat();
  waves();
  saveUrl();
}
function notices(pending) {
  const list = [];
  const lens = lenses[state.lens];
  if (demo) list.push('Sample data for design review. These are fictional games and simulated growth.');
  const stale = data.latest_snapshot && (Date.now() - Date.parse(data.latest_snapshot)) / 60000 > data.stale_minutes;
  if (stale && !demo) list.push(`The newest snapshot is ${Math.round((Date.now() - Date.parse(data.latest_snapshot)) / 3600000)} hours old, so counts may be outdated. Collection runs on a schedule that GitHub does not always keep.`);
  if (state.q.trim()) list.push('Searching every tracked game, not just this view.');
  if (state.q.trim() && !showHidden) {
    const term = state.q.trim().toLocaleLowerCase();
    const left = data.games.filter(g => isHidden(g.game_id) && (g.name.toLocaleLowerCase().includes(term) || (g.creator ?? '').toLocaleLowerCase().includes(term))).length;
    if (left) list.push(`${format.format(left)} hidden ${plural(left, 'game')} ${left === 1 ? 'matches' : 'match'} but ${left === 1 ? 'is' : 'are'} left out. Tick "Show hidden" to see ${left === 1 ? 'it' : 'them'}.`);
  }
  const frozen = data.games.filter(g => g.frozen).length;
  if (frozen && !state.frozen) list.push(`${format.format(frozen)} ${plural(frozen, 'game')} with a frozen count, usually taken down, are hidden. Tick "Show frozen counts" to see them.`);
  if (!peakHistory && !demo) list.push('Daily peakHistory is unavailable, so period changes and trend charts are blank.');
  const missing = data.games.filter(g => g.age_days == null).length;
  if (missing && (state.released !== 'any' || state.lens === 'newest')) list.push(`${format.format(missing)} tracked ${plural(missing, 'game')} have no release date yet and are left out here.`);
  if (state.released !== 'any') list.push('Released is the platform\'s created date, or the first sighting on Up-and-Coming for a game created earlier. Some games sit private for months before launch.');
  if (state.min && state.min < data.collect_floor) list.push(`Below ${format.format(data.collect_floor)} players, only games from the past 4 months are stored, down to ${format.format(data.young_floor ?? data.collect_floor)} players. See the README to change this.`);
  if (state.lens === 'charts' && !data.chart_days) list.push('Chart tracking starts with the next collection.');
  if (peakHistory && state.period > peakHistory.dates.length) list.push(`History reaches ${peakHistory.dates.length} days, so a ${state.period}-day comparison has no starting point yet.`);
  if (pending) list.push('No snapshot exists near this time because collection pauses overnight, so these games are unranked. The daily lenses above are not affected.');
  if (state.lens === 'latest') list.push('Last-run changes compare consecutive collections, even across scheduling gaps.');
  $('#notice').hidden = !list.length;
  $('#notice').classList.remove('error');
  $('#notice').textContent = list.join(' ');
}
function chips() {
  $$('#period-chips button').forEach(b => { const on = Number(b.dataset.value) === state.period; b.classList.toggle('active', on); b.setAttribute('aria-pressed', String(on)); });
  $$('#released-chips button').forEach(b => { const on = b.dataset.value === state.released; b.classList.toggle('active', on); b.setAttribute('aria-pressed', String(on)); });
  const custom = $('#period-custom');
  if (document.activeElement !== custom) custom.value = PERIODS.includes(state.period) ? '' : state.period;
  const reach = peakHistory?.dates?.length;
  if (reach) { custom.max = reach; $$('#period-chips button').forEach(b => { b.disabled = Number(b.dataset.value) > reach; }); }
}
function floorControls() {
  const list = $('#player-steps');
  if (list.dataset.floor === String(data.collect_floor)) return;
  list.dataset.floor = data.collect_floor;
  list.replaceChildren(...PLAYER_STEPS.filter(step => step >= (data.young_floor ?? data.collect_floor)).map(step => { const option = element('option'); option.value = step; return option; }));
  $('#min-players').placeholder = `${format.format(data.collect_floor)} (floor)`;
}
function waves() {
  const box = $('#wave-rows');
  box.replaceChildren();
  const list = (data.families ?? []).slice(0, 10);
  $('#wave-summary').textContent = list.length ? 'Ideas spreading across creators, found by comparing recent titles with older ones. Select one to see its games.' : 'No clone waves detected yet.';
  list.forEach(family => {
    const button = element('button', `wave-row${state.family === family.phrase ? ' active' : ''}`);
    button.setAttribute('aria-pressed', String(state.family === family.phrase));
    const change = family.median_growth_pct;
    button.append(element('span', '', `“${family.phrase}”`), element('strong', tone(change ?? 0), change == null ? '—' : signed(change, true)),
      element('small', '', `${family.recent} new from ${family.creators} creators · ${compact.format(family.total)} peak players · led by ${family.leader_name}`));
    button.title = 'Change is the median game in this wave over 7 days.';
    button.addEventListener('click', () => { state.family = state.family === family.phrase ? '' : family.phrase; $('#family').value = state.family; render(); });
    box.append(button);
  });
}
function renderLab() {
  const body = $('#lab-rows');
  body.replaceChildren();
  const signals = backtest?.signals ?? [];
  $('#lab-summary').textContent = signals.length ? 'Each signal is replayed against what happened next. Vs average compares its doubling rate with the average game. Only signals that hold up affect the score; the rest are shown for you to use, and new ones keep collecting evidence.' : 'No results yet.';
  signals.forEach(signal => {
    const tr = element('tr');
    tr.append(element('td', '', signal.name));
    tr.append(element('td', '', signal.double == null ? '—' : `${signal.double.toFixed(1)}%`));
    tr.append(element('td', '', signal.lift == null ? '—' : `${signal.lift.toFixed(1)}×`));
    tr.append(element('td', 'muted', format.format(signal.samples)));
    const status = element('td');
    const scored = IN_SCORE.has(signal.name);
    status.append(element('span', `status-pill${scored ? ' in' : ''}`, scored ? 'In score' : !signal.enough ? 'Collecting' : signal.lift >= 1.5 ? 'Promising' : signal.lift < 0.75 ? 'Warning sign' : 'No edge'));
    tr.append(status);
    body.append(tr);
  });
}
function genreHeat() {
  const groups = new Map();
  data.games.forEach(game => {
    if (!game.genre || !game.period || game.period.bound || game.players < 1000) return;
    if (!groups.has(game.genre)) groups.set(game.genre, []);
    groups.get(game.genre).push(game.period.pct);
  });
  const median = values => { const s = [...values].sort((a, b) => a - b); return s[Math.floor(s.length / 2)]; };
  const list = [...groups].filter(([, v]) => v.length >= 5).map(([name, v]) => ({name, count: v.length, median: median(v)})).sort((a, b) => b.median - a.median).slice(0, 8);
  $('#genre-summary').textContent = list.length ? `Median ${state.period}-day change among games above 1,000 players. Select a genre to filter the list.` : 'Needs more games with genre data.';
  const box = $('#genre-rows');
  box.replaceChildren();
  list.forEach(row => {
    const button = element('button', `genre-row${state.genre === row.name ? ' active' : ''}`);
    button.setAttribute('aria-pressed', String(state.genre === row.name));
    button.append(element('span', '', row.name), element('span', 'muted', `${row.count} games`), element('strong', tone(row.median), signed(row.median, true)));
    button.addEventListener('click', () => { state.genre = state.genre === row.name ? '' : row.name; $('#genre').value = state.genre; render(); });
    box.append(button);
  });
}
function renderTrust() {
  if (!backtest) { $('#trust-summary').textContent = 'The backtest has not run yet.'; return; }
  $('#trust-summary').textContent = `Replayed ${backtest.days_tested} past days across ${format.format(backtest.games_tested)} games, using only data available on each day, then checked the next ${backtest.horizon_days} days. A hit means a sustained 3-day level above both the highest level already visible and the game's record, so routine bounces do not count. Even at the top, most picks do not blow up.`;
  const rows = [
    ['All games', backtest.base_rates, backtest.observations],
    ...backtest.bands.slice().reverse().map(b => [`Score ${b.low}–${b.high}`, b, b.observations]),
    [`Top ${backtest.top_k} daily by score`, backtest.top_by_score, null],
    [`Top ${backtest.top_k} daily by 3-day %`, backtest.top_by_growth_3d, null],
    [`Top ${backtest.top_k} daily by 7-day %`, backtest.top_by_growth_7d, null],
  ];
  const body = $('#trust-rows');
  body.replaceChildren();
  rows.forEach(([label, rates, samples]) => {
    const tr = element('tr');
    tr.append(element('td', '', label));
    ['double', 'triple', 'five_x'].forEach(key => tr.append(element('td', '', rates[key] == null ? '—' : `${rates[key].toFixed(1)}%`)));
    tr.append(element('td', 'muted', samples == null ? '—' : format.format(samples)));
    body.append(tr);
  });
}

function renderBlindSpot() {
  const late = backtest?.late_arrivals, caught = backtest?.five_x_caught, today = data?.coverage;
  const parts = [];
  if (late?.games) parts.push(`${format.format(late.games)} games reached 5,000 players after tracking began, and only ${format.format(late.seen_early)} were seen under 2,000 first. A score cannot catch a game the source lists late, which is why the tracker now scans the platform directly.`);
  if (caught?.games) parts.push(`Of ${format.format(caught.games)} games that could be replayed as a 5× win, the daily top ${backtest.top_k} caught ${format.format(caught.caught)}.`);
  $('#blind-summary').textContent = parts.join(' ') || 'Waiting for the first scan of the platform\'s lists.';
  const body = $('#blind-rows');
  body.replaceChildren();
  if (!today) return;
  [['5,000+ players', today.charted_5k, today.missing_5k], ['500–4,999 players', today.charted_500, today.missing_500]].forEach(([label, total, missing]) => {
    const tr = element('tr');
    const share = Number(total) ? ` (${Math.round(missing / total * 100)}%)` : '';
    tr.append(element('td', '', label), element('td', '', format.format(total)), element('td', '', `${format.format(missing)}${share}`));
    body.append(tr);
  });
  const tr = element('tr');
  tr.append(element('td', '', 'Now read directly from the platform'), element('td', '', format.format(today.watching)), element('td', 'muted', '—'));
  body.append(tr);
}
function renderModel() {
  const summary = $('#model-summary');
  if (!modelReport) { summary.textContent = 'The model has not run yet.'; return; }
  const forward = modelReport.forward, held = modelReport.held_out;
  const graded = forward?.days ? `It has been graded on ${forward.days} ${plural(forward.days, 'day')} neither had seen.` : `Forward grading starts ${backtest?.horizon_days ?? 14} days after the first logged picks.`;
  summary.textContent = `Experimental, and the score is unchanged. The model retrains daily and logs its top picks, which are graded against the score's on days neither had seen. ${graded} The score stays in charge unless the model clearly wins that record over several weeks. Held-out rows come from games the model never trained on, a week away from its training days.`;
  const rows = [['Held out: all games', held?.base, held?.days], ['Held out: score', held?.score, held?.days], ['Held out: model', held?.model, held?.days],
    ['Forward test: score', forward?.score, forward?.days], ['Forward test: model', forward?.model, forward?.days]];
  const body = $('#model-rows');
  body.replaceChildren();
  rows.forEach(([label, rates, days]) => {
    const tr = element('tr');
    tr.append(element('td', '', label));
    ['double', 'triple', 'five_x'].forEach(key => tr.append(element('td', '', rates?.[key] == null ? '—' : `${rates[key].toFixed(1)}%`)));
    tr.append(element('td', 'muted', days == null ? '—' : format.format(days)));
    body.append(tr);
  });
}

function showView() {
  $$('[data-view]').forEach(button => { const on = button.dataset.view === state.view; button.classList.toggle('active', on); button.setAttribute('aria-pressed', String(on)); });
  $('#view-watchlist').hidden = state.view !== 'watchlist';
  $('#view-trends').hidden = state.view !== 'trends';
  $('#view-picks').hidden = state.view !== 'picks';
}
function setView(view) {
  state.view = view;
  showView();
  if (view === 'trends') renderTrends();
  if (view === 'picks') renderPicks();
  saveUrl();
}
/* Trend dates are whole UTC days, so they are read as UTC midnight and shown in UTC. */
const dayDate = text => new Date(`${text}T00:00:00Z`);
const dayText = text => text ? shortDate.format(dayDate(text)) : '—';
const daysBefore = (text, days) => new Date(dayDate(text).getTime() - days * DAY).toISOString().slice(0, 10);
function listText(items) {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`;
}
function gameLink(id, name) {
  if (!id) return element('span', '', name);
  const link = element('a', '', name);
  link.href = `https://www.roblox.com/games/${encodeURIComponent(id)}`;
  link.target = '_blank'; link.rel = 'noopener noreferrer';
  return link;
}
/* trends.json names the phrase that finds a keyword's games, since a label such as "Verb a/an ___"
   cannot be turned into one; null means no single phrase does, so the keyword is not clickable. */
const searchPhrase = item => typeof item?.search === 'string' && item.search.trim() ? item.search.trim() : null;
function searchKeyword(phrase) {
  state.q = phrase;
  $('#name-search').value = state.q;
  setView('watchlist');
  render();
  $('.board').scrollIntoView({block: 'start'});
  $('#name-search').focus({preventScroll: true});
}
async function loadTrends() {
  try { trends = await fetchJson(demo ? 'demo-trends.json' : 'trends.json'); } catch { trends = trends ?? null; }
  renderTrends();
}
function renderTrends() {
  const lists = [trends?.alerts, trends?.keywords, trends?.search?.new_young, trends?.search?.gaps];
  const ready = lists.some(list => Array.isArray(list) && list.length);
  $('#trends-body').hidden = !ready;
  $('#trends-empty').hidden = ready;
  if (!ready) {
    $('#trends-empty').textContent = trends === undefined ? 'Loading trends…' : 'Trends start after the next collection run.';
    return;
  }
  const keywords = trends.keywords ?? [];
  const summary = trends.summary ?? {};
  const generated = trends.generated_at ? ` · updated ${new Date(trends.generated_at).toLocaleString()}` : '';
  $('#trends-subtitle').textContent = demo ? 'Design preview · fictional keywords and games.' : `Keywords from game titles, counted when a game is first seen. Through ${dayText(trends.through)}${generated}.`;
  [['#tile-alerts', 'alerts_7d'], ['#tile-rising', 'rising'], ['#tile-saturating', 'saturating'], ['#tile-gaps', 'search_gaps']].forEach(([selector, key]) => {
    $(selector).textContent = summary[key] == null ? '—' : format.format(summary[key]);
  });
  trendAlerts(keywords);
  keywordBoard(keywords);
  searchLists();
  const growers = keywords.filter(k => k.keeps_growing === true).map(k => k.label);
  const growth = !growers.length ? 'Most keywords help a game start big rather than keep it growing.'
    : growers.length <= 5 ? `Most keywords help a game start big; only ${listText(growers)} also went with faster growth.`
    : `Most keywords help a game start big; the ${growers.length} marked Yes under Keeps growing also went with faster growth.`;
  $('#trend-note').textContent = `An alert marks a strong keyword, not a timing edge: launching right after one did no better than launching the same keyword at other times. ${growth}`;
}
const TREND_ROWS = {alerts: 12, keywords: 25};
let showAllAlerts = false, showAllKeywords = false;
function trendAlerts(keywords) {
  const labels = new Map(keywords.map(k => [k.keyword, k.label]));
  // An alert's players field is the leader's peak on the last complete day; the live count is
  // fresher, so it is shown whenever the leader is in the current snapshot.
  const live = new Map((data?.games ?? []).map(g => [String(g.game_id), g.players]));
  const peakDay = trends.through ? ` (${dayText(trends.through)})` : '';
  const body = $('#alert-rows');
  body.replaceChildren();
  const alerts = trends.alerts ?? [];
  if (!alerts.length) {
    const tr = element('tr'), td = element('td', 'empty', 'No trend alerts in the past 14 days.');
    td.colSpan = 6; tr.append(td); body.append(tr);
    return;
  }
  // The two newest days are marked, since an alert matters most while it is fresh.
  const fresh = trends.through ? daysBefore(trends.through, 1) : null;
  const shownAlerts = showAllAlerts ? alerts : alerts.slice(0, TREND_ROWS.alerts);
  shownAlerts.forEach(alert => {
    const tr = element('tr');
    tr.append(element('td', 'muted', dayText(alert.date)));
    const game = element('td');
    game.append(gameLink(alert.leader_game_id, alert.leader_name || 'Unnamed game'));
    tr.append(game);
    const keyword = element('td');
    const phrase = searchPhrase(alert), label = labels.get(alert.keyword) ?? alert.label ?? alert.keyword;
    const tips = [];
    if (phrase) {
      const chip = element('button', 'kw-chip link', label);
      chip.addEventListener('click', () => searchKeyword(phrase));
      keyword.append(chip);
      tips.push(`Search the watchlist for "${phrase}"`);
    } else keyword.append(element('span', 'kw-chip', label));
    if (alert.also?.length) tips.push(`Also matches: ${alert.also.join(', ')}`);
    if (tips.length) keyword.title = tips.join('. ');
    tr.append(keyword);
    const now = live.get(String(alert.leader_game_id));
    const players = element('td', 'num');
    if (now != null) {
      players.append(format.format(now), element('small', 'interval', 'now'));
      players.title = `Playing now in the latest snapshot.${alert.players == null ? '' : ` Peak on the last complete day${peakDay}: ${format.format(alert.players)}.`}`;
    } else if (alert.players != null) {
      players.append(format.format(alert.players), element('small', 'interval', 'peak'));
      players.title = `Peak on the last complete day${peakDay}; the game is not in the latest snapshot.`;
    } else players.append('—');
    tr.append(players);
    tr.append(element('td', 'num', alert.creators_7d == null ? '—' : format.format(alert.creators_7d)));
    const status = element('td');
    const text = element('span', `trend-status ${alert.status}`, TREND_STATUS[alert.status] ?? alert.status ?? '—');
    if (fresh && alert.date >= fresh) text.append(element('span', 'badge rising', 'NEW'));
    status.append(text);
    tr.append(status);
    body.append(tr);
  });
  moreRow(body, 6, alerts.length, TREND_ROWS.alerts, showAllAlerts, () => { showAllAlerts = !showAllAlerts; trendAlerts(keywords); }, 'alerts');
}
/* A table starts short; one button shows the rest, and the same button folds it again.
   A list that fits within the limit gets no button, whichever way it was left. */
function moreRow(body, span, total, limit, open, toggle, noun) {
  if (total <= limit) return;
  const tr = element('tr'), td = element('td', 'more-cell');
  td.colSpan = span;
  const button = element('button', 'quiet small', open ? `Show fewer ${noun}` : `Show ${format.format(total - limit)} more ${noun}`);
  // The toggle rebuilds the table, so focus moves to the new button rather than the page top.
  button.addEventListener('click', () => { toggle(); body.querySelector('.more-cell button')?.focus(); });
  td.append(button); tr.append(td); body.append(tr);
}
/* Hits need a week to prove themselves, so they cover an earlier window than the 14 days of new games. */
function hitsWindowText() {
  const range = trends.hits_window;
  return range?.from && range?.to ? `games first seen ${dayText(range.from)} – ${dayText(range.to)}` : 'recent new games';
}
function keywordBoard(keywords) {
  const hitText = `Hits: ${hitsWindowText()} that held 5,000+ players within a week, against what games launched the same weeks got.`;
  $('#scoreboard-note').textContent = `${hitText} New games counts the past 14 days. Select a keyword to search the watchlist for it.`;
  $$('#trend-filter button').forEach(button => {
    const id = button.dataset.value;
    const count = id === 'all' ? keywords.filter(k => k.status !== 'too_few').length : keywords.filter(k => k.status === id).length;
    button.replaceChildren(button.dataset.label, element('small', '', format.format(count)));
    button.classList.toggle('active', id === trendFilter);
    button.setAttribute('aria-pressed', String(id === trendFilter));
  });
  const body = $('#keyword-rows');
  body.replaceChildren();
  // Keywords with too few new games to judge are left out of All, which would otherwise run to
  // nearly 200 rows; the filter chips still count every keyword.
  const matching = keywords.filter(k => trendFilter === 'all' ? k.status !== 'too_few' : k.status === trendFilter);
  const shown = showAllKeywords ? matching : matching.slice(0, TREND_ROWS.keywords);
  if (!shown.length) {
    const label = TREND_FILTERS.find(f => f[0] === trendFilter)?.[1] ?? trendFilter;
    const tr = element('tr'), td = element('td', 'empty', keywords.length ? `No keywords marked ${label} right now.` : 'No keywords to score yet.');
    td.colSpan = 7; tr.append(td); body.append(tr);
    return;
  }
  shown.forEach(item => {
    const tr = element('tr');
    const name = element('td');
    const phrase = searchPhrase(item);
    if (phrase) {
      const button = element('button', 'kw-button', item.label || item.keyword);
      button.title = `Search the watchlist for "${phrase}"`;
      button.addEventListener('click', () => searchKeyword(phrase));
      name.append(button);
    } else {
      const text = element('span', 'kw-name', item.label || item.keyword);
      text.title = 'No single search phrase finds this keyword\'s games.';
      name.append(text);
    }
    if (item.alltime_games != null) name.append(element('small', 'interval', `${format.format(item.alltime_games)} games all time${item.alltime_hit_pct == null ? '' : ` · ${item.alltime_hit_pct.toFixed(1)}% hits`}`));
    tr.append(name);
    const fresh = element('td', 'num');
    fresh.append(element('span', 'delta', format.format(item.new_games_14d ?? 0)));
    if (item.new_games_prev_14d != null) fresh.append(element('small', 'interval', `from ${format.format(item.new_games_prev_14d)}`));
    if (item.share_new_pct != null) fresh.title = `${item.share_new_pct.toFixed(1)}% of all new games in the past 14 days. "From" is the 14 days before.`;
    tr.append(fresh);
    tr.append(weeklyCell(item.weekly ?? []));
    const hits = element('td', 'num', `${format.format(item.hits_14d ?? 0)} vs ${item.expected_14d == null ? '—' : item.expected_14d.toFixed(1)}`);
    hits.title = `Hits: ${hitsWindowText()} that held 5,000+ players within a week. Expected: what games launched the same weeks got.`;
    tr.append(hits);
    tr.append(element('td', item.starts_big ? 'positive' : 'muted', item.starts_big == null ? '—' : item.starts_big ? 'Yes' : 'No'));
    tr.append(element('td', item.keeps_growing ? 'positive' : 'muted', item.keeps_growing == null ? '—' : item.keeps_growing ? 'Yes' : 'No edge'));
    const status = element('td');
    status.append(element('span', `status-chip ${item.status}`, (TREND_STATUS[item.status] ?? item.status ?? '—').toUpperCase()));
    tr.append(status);
    body.append(tr);
  });
  moreRow(body, 7, matching.length, TREND_ROWS.keywords, showAllKeywords, () => { showAllKeywords = !showAllKeywords; keywordBoard(keywords); }, 'keywords');
}
function weeklyCell(weeks) {
  const td = element('td');
  const counts = weeks.map(w => w.new_games);
  if (counts.filter(v => v != null).length < 2) { td.append(element('span', 'muted', '—')); return td; }
  const text = `New games per week from ${dayText(weeks[0].week)}: ${counts.map(v => v ?? '—').join(', ')}`;
  td.title = text;
  td.append(sparkLine(counts, 84, 24), element('span', 'sr-only', text));
  return td;
}
function searchLists() {
  const search = trends.search ?? {};
  const checked = search.date ? ` Checked ${dayText(search.date)}.` : '';
  $('#search-new-note').textContent = `Young games showing up in the platform's own search suggestions.${checked}`;
  const empty = search.date ? 'Nothing found on the last check.' : 'Search suggestions have not been checked yet.';
  const young = $('#search-new');
  young.replaceChildren();
  (search.new_young ?? []).forEach(item => {
    const li = element('li'), text = element('div');
    text.append(element('strong', '', item.query));
    const detail = element('small');
    const sameName = (item.name ?? '').toLocaleLowerCase() === item.query.toLocaleLowerCase();
    if (item.name && !sameName) detail.append(gameLink(item.game_id, item.name), ' · ');
    detail.append(item.created ? `created ${dayText(item.created)}` : 'creation date unknown');
    text.append(detail);
    const tracked = item.peak != null && item.peak > 0;
    li.append(text, element('span', `side${tracked ? '' : ' new'}`, tracked ? `${format.format(item.peak)} peak` : 'Not tracked yet'));
    young.append(li);
  });
  if (!young.children.length) young.append(element('li', 'empty-item', empty));
  const gaps = $('#search-gaps');
  gaps.replaceChildren();
  (search.gaps ?? []).forEach(item => {
    const li = element('li'), text = element('div');
    text.append(element('strong', '', item.query));
    if (item.best_name) text.append(element('small', '', `Best: ${item.best_name}`));
    li.append(text, element('span', 'side gap', item.best_name ? `best match ${format.format(item.best_players ?? 0)} ${plural(item.best_players, 'player')}` : 'No matching game'));
    gaps.append(li);
  });
  if (!gaps.children.length) gaps.append(element('li', 'empty-item', empty));
}

/* Early picks: a hand-checked list and the young games it has not checked, judged on day two. */
async function loadPicks() {
  try { picks = await fetchJson(demo ? 'demo-picks.json' : 'picks.json'); } catch { picks = picks ?? null; }
  renderPicks();
}
const pickNumber = n => n == null ? '—' : format.format(n);
function agoText(days) {
  if (days < 1 / 24) return 'just now';
  if (days < 1) { const hours = Math.round(days * 24); return `${hours} ${plural(hours, 'hour')} ago`; }
  const whole = Math.floor(days);
  return `${format.format(whole)} ${plural(whole, 'day')} ago`;
}
const ratioText = ratio => `${ratio.toFixed(2).replace(/0$/, '')}×`;
function gateLabel(row) {
  if (row.gate === 'passed_strong') return `Passed (${picks?.rule?.strong_ratio ?? 2}×)`;
  if (row.gate === 'failed') return row.day_two_missing ? 'Dropped on day 2' : 'Grew too little';
  return GATES[row.gate] ?? '—';
}
function renderPicks() {
  renderHiddenControls();
  const checked = Array.isArray(picks?.checked) ? picks.checked : [];
  const candidates = Array.isArray(picks?.candidates) ? picks.candidates : [];
  const climbing = Array.isArray(picks?.climbing) ? picks.climbing : [];
  const ready = Boolean(checked.length || candidates.length || climbing.length);
  $('#picks-body').hidden = !ready;
  $('#picks-empty').hidden = ready;
  if (!ready) {
    $('#picks-empty').textContent = picks === undefined ? 'Loading early picks…' : 'Early picks start after the next collection run.';
    return;
  }
  const checkedAt = picks.checked_at ? new Date(picks.checked_at) : null;
  const known = checkedAt && !Number.isNaN(checkedAt.getTime());
  const age = known ? Math.max(0, (Date.now() - checkedAt.getTime()) / DAY) : null;
  const stale = checked.length > 0 && (age == null || age > STALE_DAYS);
  $('#picks-subtitle').textContent = demo ? 'Design preview · fictional games.'
    : !checked.length ? 'No hand-checked list yet. The new early games below update on every run.'
    : known ? `Checked by hand ${agoText(age)} (${checkedAt.toLocaleString()}). The new early games update on every run.`
    : 'Checked by hand, but the list has no check date. The new early games update on every run.';
  const staleNote = $('#checked-stale');
  staleNote.hidden = !stale || demo;
  staleNote.textContent = age == null ? 'This list has no check date, so its calls may be out of date. Check each game again before acting on it.'
    : `This list is ${format.format(Math.floor(age))} ${plural(Math.floor(age), 'day')} old. Its calls are out of date: check each game again before acting on it.`;
  const counts = picks.counts ?? {};
  [['#tile-port', counts.port], ['#tile-decide', counts.decide], ['#tile-new', counts.candidates], ['#tile-climbing', counts.climbing], ['#tile-passed', counts.candidates_passed]].forEach(([selector, value]) => {
    $(selector).textContent = value == null ? '—' : format.format(value);
  });
  // The checked tiles fade, and say so, once the list is out of date.
  [['#tile-port', 'Checked and worth building now'], ['#tile-decide', 'Checked, waiting on one more day']].forEach(([selector, note]) => {
    const tile = $(selector).closest('.tile');
    tile.classList.toggle('stale-tile', stale && !demo);
    tile.querySelector('small').textContent = stale && !demo ? (age == null ? 'From a list with no check date' : `From a list ${format.format(Math.floor(age))} ${plural(Math.floor(age), 'day')} old`) : note;
  });
  const rule = picks.rule ?? {};
  $('#tile-new-note').textContent = `Not checked yet, ${pickNumber(rule.min_players ?? 150)} to ${pickNumber(rule.max_players ?? 6000)} players`;
  $('#tile-passed-note').textContent = `New games at ${pickNumber(rule.shortlist_players ?? 1000)}+ that grew at least ${rule.pass_ratio ?? 1.25}× on day 2`;
  // Said once: the hand-written note usually says it already.
  $('#checked-note').textContent = picks.note || 'Each game was checked by hand. Calls go stale within days, so check a game again before acting on it.';
  checkedTable(checked);
  climbingTable(climbing);
  candidateTable(candidates);
  scoreTable(Array.isArray(picks.scorecard) ? picks.scorecard : []);
  $('#climbing-note').textContent = `Young games whose average over the last ${rule.climb_hours ?? 3} hours is at least ${rule.climb_ratio ?? 1.5}× the same hours yesterday, at ${pickNumber(rule.climb_min_players ?? 500)} to ${pickNumber(rule.climb_max_players ?? 10000)} players. It catches games that were first seen small, which the day 2 rule below misses. A quick check on a few days of data found that these games usually kept growing 2 to 3 times as often as other young games, but most still did not. Checked games stay in the list with their call, so a rejected game that climbs shows up here.`;
  const shortlist = pickNumber(rule.shortlist_players ?? 1000);
  $('#candidates-note').textContent = `Young games the list above has not checked: released in the past ${rule.early_released_days ?? 14} days, or tracked ${rule.early_tracked_days ?? 7} days or less and released in the past ${rule.early_max_released_days ?? 60} days (or with no known release date). The rule: take a game's best player count on the first UTC day it is seen (day 1). With ${shortlist} or more, it passes when the next full day (day 2) reaches at least ${rule.pass_ratio ?? 1.25}× day 1, and ${rule.strong_ratio ?? 2}× is a strong pass. Games under ${shortlist} on day 1 were not part of the test. A day with fewer than ${rule.min_readings ?? 12} readings gives no verdict, since a best of a few readings is not fair against a best of many. Games found in a bulk scan come after real launches with the same result. Title scores are added by hand when a game is checked.`;
  $('#picks-note').textContent = `Fortnite title matches count islands whose title has every main word of the game's title. A match only says the idea's words are taken. It does not check how the island plays or how many people play it.${picks.generated_at ? ` Updated ${new Date(picks.generated_at).toLocaleString()}.` : ''}`;
}
function pickGame(row, badges) {
  const td = element('td');
  const box = element('div', 'pick-game');
  const link = gameLink(row.game_id, row.name || row.title || 'Unnamed game');
  if (link.tagName === 'A') link.title = row.title && row.name && row.title !== row.name ? `Checked as "${row.title}"` : row.name || '';
  box.append(link);
  const tags = element('div', 'badges');
  badges.forEach(([text, kind, tip]) => { const badge = element('span', `badge ${kind}`, text); if (tip) badge.title = tip; tags.append(badge); });
  if (row.bulk) { const badge = element('span', 'badge', 'FOUND IN A BULK SCAN'); badge.title = 'First seen during a wide scan of the platform\'s lists, so its first day here may not be its real first day.'; tags.append(badge); }
  if (tags.children.length) box.append(tags);
  td.append(box);
  return td;
}
function gateText(row) {
  const label = gateLabel(row);
  if (row.ratio != null) return `${label} · ${ratioText(row.ratio)}`;
  if (row.ratio_so_far != null) return `${label} · ${ratioText(row.ratio_so_far)} so far`;
  return label;
}
const readingsText = count => count == null ? '' : ` from ${format.format(count)} ${plural(count, 'reading')}`;
function dayTitle(row) {
  if (!row.first_day) return 'No first sighting on record.';
  const second = daysBefore(row.first_day, -1);
  const one = row.day_one == null ? 'no reading' : `best ${format.format(row.day_one)}${row.day_one_so_far ? ' so far' : ''}${readingsText(row.day_one_readings)}`;
  const missing = row.unlisted ? 'no reading. The game is not in the index, so the tracker may have missed its reads; no verdict' : 'no reading, so it fell under the collection floor';
  const two = row.day_two != null ? `best ${format.format(row.day_two)}${readingsText(row.day_two_readings)}` : row.day_two_missing ? missing : row.day_two_so_far != null ? `best ${format.format(row.day_two_so_far)} so far` : 'not started yet';
  const thin = row.gate === 'thin' ? ` Each day needs at least ${picks?.rule?.min_readings ?? 12} readings before the two are compared.` : '';
  return `Day 1 (${dayText(row.first_day)}, UTC): ${one}. Day 2 (${dayText(second)}): ${two}.${thin}`;
}
function dayTwoText(row) {
  if (row.day_two != null) return format.format(row.day_two);
  if (row.day_two_missing) return 'No reading';
  if (row.day_two_so_far != null) return `${format.format(row.day_two_so_far)} so far`;
  return 'Not yet';
}
function gateChip(row) {
  const chip = element('span', `gate-chip ${row.gate ?? 'none'}`, gateLabel(row));
  chip.title = dayTitle(row);
  return chip;
}
function groupRow(body, span, label, count, extra) {
  const tr = element('tr', 'group-row');
  const td = element('td');
  td.colSpan = span;
  td.append(element('strong', '', label), element('span', 'muted', `· ${format.format(count)} ${plural(count, 'game')}`));
  if (extra) td.append(extra);
  tr.append(td);
  body.append(tr);
}
function emptyRow(body, span, text) {
  const tr = element('tr'), td = element('td', 'empty', text);
  td.colSpan = span; tr.append(td); body.append(tr);
}
function checkedTable(rows) {
  const span = 8;
  const body = $('#checked-rows');
  body.replaceChildren();
  const visibleRows = rows.filter(row => showHidden || !isHidden(row.game_id));
  if (!visibleRows.length) { emptyRow(body, span, rows.length ? 'Every checked game is hidden. Tick "Show hidden" to see them.' : 'No hand-checked games yet.'); return; }
  const known = new Set(CALL_GROUPS.map(([call]) => call));
  const groups = [...CALL_GROUPS, ...[...new Set(visibleRows.map(row => row.call).filter(call => !known.has(call)))].map(call => [call, call ? String(call) : 'Other'])];
  groups.forEach(([call, label]) => {
    const members = visibleRows.filter(row => row.call === call);
    if (!members.length) return;
    let extra = null;
    if (call === 'rejected') {
      extra = element('button', 'quiet small', showRejected ? 'Hide rejected' : `Show ${format.format(members.length)} rejected`);
      extra.dataset.toggleRejected = '';
      extra.setAttribute('aria-expanded', String(showRejected));
      extra.addEventListener('click', () => {
        showRejected = !showRejected;
        checkedTable(picks?.checked ?? []);
        body.querySelector('[data-toggle-rejected]')?.focus();  // The rebuild replaced the button.
      });
    }
    groupRow(body, span, label, members.length, extra);
    if (call === 'rejected' && !showRejected) return;
    members.forEach(row => body.append(checkedRow(row)));
  });
}
function checkedRow(row) {
  const tr = element('tr', isHidden(row.game_id) ? 'is-hidden' : '');
  tr.append(hideCell(row.game_id, row.name || row.title));
  const badges = [];
  if (row.not_tracked) badges.push(['NOT TRACKED NOW', 'warn', 'The tracker no longer sees this game, often because it fell under the collection floor or was taken down.']);
  if (row.frozen) badges.push(['FROZEN COUNT', 'warn', 'The same count for days, which usually means the game was taken down.']);
  tr.append(pickGame(row, badges));
  const players = element('td', 'num');
  if (row.players == null) {
    players.append(element('span', 'muted', '—'));
    if (row.checked_players != null) players.append(element('small', 'interval', `was ${format.format(row.checked_players)}`));
  } else {
    players.append(element('span', 'delta', format.format(row.players)));
    if (row.change_pct != null) players.append(element('small', `interval ${tone(row.change_pct)}`, `${signed(row.change_pct, true)} since checked`));
    if (row.growth != null) players.append(element('small', `interval ${row.growth >= 1 ? 'positive' : 'negative'}`, `${ratioText(row.growth)} same hours yesterday`));
  }
  if (row.checked_players != null) players.title = `${format.format(row.checked_players)} players when checked`;
  tr.append(players);
  const days = element('td', 'num');
  if (row.day_one == null) days.append(element('span', 'muted', '—'));
  else days.append(element('span', 'delta', `${format.format(row.day_one)} → ${dayTwoText(row)}`), element('small', `interval gate-text ${row.gate ?? ''}`, gateText(row)));
  days.title = dayTitle(row);
  tr.append(days);
  tr.append(element('td', row.released_days == null ? 'muted' : '', ageText(row.released_days)));
  tr.append(element('td', 'num', row.title_score == null ? '—' : `${row.title_score}/10`));
  const fortnite = element('td');
  const status = String(row.fortnite_status ?? '').toUpperCase();
  if (status) {
    const [label, meaning] = FORTNITE_STATUS[status] ?? [status, ''];
    const chip = element('span', `status-chip fn-${status.toLowerCase().replace(/[^a-z_-]/g, '')}`, label);
    if (meaning) chip.title = meaning;
    fortnite.append(chip);
  }
  if (row.fortnite_best) { const text = element('p', 'pick-text', row.fortnite_best); text.title = row.fortnite_best; fortnite.append(text); }
  if (!fortnite.children.length) fortnite.append(element('span', 'muted', '—'));
  tr.append(fortnite);
  const why = element('td');
  if (row.reason) { const text = element('p', 'pick-text wide', row.reason); text.title = row.reason; why.append(text); } else why.append(element('span', 'muted', '—'));
  tr.append(why);
  return tr;
}
function candidateTable(rows) {
  const span = 9;
  const body = $('#candidate-rows');
  body.replaceChildren();
  const visibleRows = rows.filter(row => showHidden || !isHidden(row.game_id));
  if (!visibleRows.length) emptyRow(body, span, rows.length ? 'Every new early game here is hidden. Tick "Show hidden" to see them.' : 'No new early games right now.');
  const shown = showAllCandidates ? visibleRows : visibleRows.slice(0, PICK_ROWS);
  shown.forEach(row => body.append(candidateRow(row)));
  moreRow(body, span, visibleRows.length, PICK_ROWS, showAllCandidates, () => { showAllCandidates = !showAllCandidates; candidateTable(picks?.candidates ?? []); }, 'games');
  const cut = picks?.candidates_cut ?? 0;
  $('#candidates-cut').hidden = !cut;
  $('#candidates-cut').textContent = cut ? `${format.format(cut)} more early ${plural(cut, 'game')} are not listed. The list keeps the ${format.format(rows.length)} that rank best by the rule, then by players.` : '';
}
function climbingTable(rows) {
  const span = 7;
  const body = $('#climbing-rows');
  body.replaceChildren();
  const visibleRows = rows.filter(row => showHidden || !isHidden(row.game_id));
  if (!visibleRows.length) emptyRow(body, span, rows.length ? 'Every climbing game is hidden. Tick "Show hidden" to see them.' : 'No young game is climbing fast enough right now.');
  const shown = showAllClimbing ? visibleRows : visibleRows.slice(0, CLIMB_ROWS);
  shown.forEach(row => body.append(climbingRow(row)));
  moreRow(body, span, visibleRows.length, CLIMB_ROWS, showAllClimbing, () => { showAllClimbing = !showAllClimbing; climbingTable(picks?.climbing ?? []); }, 'games');
  const cut = picks?.climbing_cut ?? 0;
  $('#climbing-cut').hidden = !cut;
  $('#climbing-cut').textContent = cut ? `${format.format(cut)} slower ${plural(cut, 'climber')} not listed.` : '';
}
function climbingRow(row) {
  const tr = element('tr', isHidden(row.game_id) ? 'is-hidden' : '');
  tr.append(hideCell(row.game_id, row.name));
  const badges = row.genre ? [[row.genre, 'tag-badge']] : [];
  const call = CALL_GROUPS.find(([key]) => key === row.call);
  if (call) badges.push([call[1].toUpperCase(), row.call === 'rejected' ? 'warn' : '', 'The call in the checked list above.']);
  tr.append(pickGame(row, badges));
  tr.append(element('td', 'num', pickNumber(row.players)));
  const growth = element('td', 'num');
  growth.append(element('span', 'delta positive', ratioText(row.growth)), element('small', 'interval', `${pickNumber(row.average_before)} → ${pickNumber(row.average)}`));
  growth.title = `Average players over the last ${picks?.rule?.climb_hours ?? 3} hours: ${pickNumber(row.average)}. The same hours yesterday: ${pickNumber(row.average_before)}.`;
  tr.append(growth);
  tr.append(element('td', 'num', row.like_pct == null ? '—' : `${Math.round(row.like_pct)}%`));
  tr.append(element('td', row.released_days == null ? 'muted' : '', ageText(row.released_days)));
  tr.append(matchCell(row.fortnite));
  return tr;
}
function scoreTable(rows) {
  const body = $('#score-rows');
  body.replaceChildren();
  const labels = new Map([...CALL_GROUPS, ['climbing', 'Climbing now']]);
  const logged = rows.filter(row => row.logged);
  if (!logged.length) { emptyRow(body, 6, 'Nothing logged yet.'); return; }
  const share = (count, total) => total ? `${count} (${Math.round(100 * count / total)}%)` : '—';
  logged.forEach(row => {
    const tr = element('tr');
    tr.append(element('td', '', labels.get(row.kind) ?? row.kind));
    const graded = element('td', 'num', pickNumber(row.graded));
    if (row.logged > row.graded) graded.append(element('small', 'interval', `${format.format(row.logged - row.graded)} waiting`));
    tr.append(graded, element('td', 'num', share(row.grew, row.graded)), element('td', 'num', share(row.doubled, row.graded)),
      element('td', 'num', share(row.big, row.graded)), element('td', 'num', row.median == null ? '—' : ratioText(row.median)));
    body.append(tr);
  });
}
function candidateRow(row) {
  const tr = element('tr', isHidden(row.game_id) ? 'is-hidden' : '');
  tr.append(hideCell(row.game_id, row.name));
  tr.append(pickGame(row, row.genre ? [[row.genre, 'tag-badge']] : []));
  tr.append(element('td', 'num', pickNumber(row.players)));
  const seen = element('td');
  seen.append(element('span', '', dayText(row.first_day)));
  if (row.days_tracked != null) seen.append(element('small', 'interval', row.days_tracked < 1 ? 'today' : `${row.days_tracked} ${plural(row.days_tracked, 'day')} ago`));
  if (row.first_seen) seen.title = `First seen ${new Date(row.first_seen).toLocaleString()}`;
  tr.append(seen);
  const one = element('td', 'num');
  one.append(element('span', row.day_one == null ? 'muted' : '', pickNumber(row.day_one)));
  if (row.day_one_so_far) one.append(element('small', 'interval', 'so far'));
  one.title = dayTitle(row);
  tr.append(one);
  const two = element('td', 'num');
  two.append(element('span', row.day_two == null && row.day_two_so_far == null ? 'muted' : '', dayTwoText(row)));
  const ratio = row.ratio ?? row.ratio_so_far;
  if (ratio != null) two.append(element('small', `interval ${ratio >= 1 ? 'positive' : 'negative'}`, `${ratioText(ratio)} day 1${row.ratio == null ? ' so far' : ''}`));
  two.title = dayTitle(row);
  tr.append(two);
  const gateCell = element('td');
  gateCell.append(gateChip(row));
  tr.append(gateCell);
  tr.append(element('td', row.released_days == null ? 'muted' : '', ageText(row.released_days)));
  tr.append(matchCell(row.fortnite));
  return tr;
}
/* How many Fortnite islands share the title's main words. */
function matchCell(found) {
  const fortnite = element('td');
  if (!found) fortnite.append(element('span', 'muted', 'not checked yet'));
  else if (found.count == null) { fortnite.append(element('span', 'muted', 'No title words')); fortnite.title = 'The title has no words left to match once tags and small words are removed.'; }
  else {
    fortnite.append(element('span', found.count ? 'delta' : 'muted', `${format.format(found.count)} ${plural(found.count, 'island')}`));
    const words = (found.words ?? []).join(' + ');
    fortnite.title = [`Fortnite islands whose title has all of: ${words}.`, found.examples?.length ? `For example: ${found.examples.join(' · ')}` : '', 'A title match only, not a check of how they play or how many people play them.'].filter(Boolean).join(' ');
    if (found.examples?.length) fortnite.append(element('small', 'interval pick-example', found.examples[0]));
    if (found.newest) fortnite.append(element('small', 'interval', `newest ${dayText(found.newest.slice(0, 10))}`));
  }
  return fortnite;
}

function saveUrl() {
  const next = new URLSearchParams();
  if (demo) next.set('demo', '1');
  for (const key of Object.keys(DEFAULTS)) {
    if (state[key] !== DEFAULTS[key] && state[key] !== -Infinity) next.set(key, state[key]);
  }
  if (sortKey) { next.set('sort', sortKey); next.set('dir', direction); }
  // Always name the lens alongside other settings, so readUrl can tell these links from old ones.
  // The view is not a watchlist setting, so it alone does not need the lens.
  if ([...next.keys()].some(key => key !== 'demo' && key !== 'view') && !next.has('lens')) next.set('lens', state.lens);
  const text = next.toString();
  try { window.history.replaceState(null, '', text ? `?${text}` : location.pathname); } catch {}
}
function readUrl() {
  for (const key of Object.keys(DEFAULTS)) {
    if (!query.has(key)) continue;
    const raw = query.get(key);
    if (typeof DEFAULTS[key] === 'boolean') state[key] = raw === 'true';
    else if (typeof DEFAULTS[key] === 'number') { const n = Number(raw); if (Number.isFinite(n)) state[key] = n; }
    else state[key] = raw;
  }
  // Links saved while Breakout radar was the default carry filters but no lens.
  if (!query.has('lens') && [...query.keys()].some(key => (key in DEFAULTS && key !== 'view') || key === 'sort')) state.lens = 'radar';
  if (!lenses[state.lens]) state.lens = DEFAULTS.lens;
  if (!VIEWS.includes(state.view)) state.view = DEFAULTS.view;
  state.period = Math.max(1, Math.round(state.period));
  if (query.has('sort')) { sortKey = query.get('sort'); direction = query.get('dir') === '1' ? 1 : -1; }
}
function controls() {
  PERIODS.forEach(days => { const b = element('button', 'chip', `${days}d`); b.dataset.value = days; b.addEventListener('click', () => { state.period = days; render(); }); $('#period-chips').append(b); });
  RELEASED.forEach(([id, label]) => { const b = element('button', 'chip', label); b.dataset.value = id; b.addEventListener('click', () => { state.released = id; render(); }); $('#released-chips').append(b); });
  for (const [key, [selector, options]] of Object.entries(SELECTS)) {
    const select = $(selector);
    options.forEach(([id, label]) => { const option = element('option', '', label); option.value = id; select.append(option); });
    select.value = state[key];
    select.addEventListener('change', () => { state[key] = typeof DEFAULTS[key] === 'number' ? Number(select.value) : select.value; render(); });
  }
  $('#genre').addEventListener('change', event => { state.genre = event.target.value; render(); });
  $('#family').addEventListener('change', event => { state.family = event.target.value; render(); });
  $('#chart').addEventListener('change', event => { state.chart = event.target.value; render(); });
  const chartSelect = $('#chart');
  [['', 'Any'], ...CHARTS].forEach(([id, label]) => { const option = element('option', '', label); option.value = id; chartSelect.append(option); });
  chartSelect.value = state.chart;
  for (const [key, selector] of [['min', '#min-players'], ['max', '#max-players']]) {
    const input = $(selector);
    if (state[key]) input.value = state[key];
    input.addEventListener('input', () => { state[key] = Math.max(0, Number(input.value) || 0); render(); });
  }
  $('#name-search').value = state.q;
  $('#name-search').addEventListener('input', event => { state.q = event.target.value; render(); });
  $('#show-frozen').checked = state.frozen;
  $('#show-frozen').addEventListener('change', event => { state.frozen = event.target.checked; render(); });
  $('#hide-spikes').checked = !state.spikes;
  $('#hide-spikes').addEventListener('change', event => { state.spikes = !event.target.checked; render(); });
  $('#starred').checked = state.starred;
  $('#starred').addEventListener('change', event => { state.starred = event.target.checked; render(); });
  $('#period-custom').addEventListener('change', event => {
    const days = Math.round(Number(event.target.value));
    if (days >= 1) { state.period = days; render(); }
  });
  $$('[data-lens]').forEach(button => button.addEventListener('click', () => { state.lens = button.dataset.lens; sortKey = null; render(); }));
  $('#reset').addEventListener('click', () => {
    Object.assign(state, DEFAULTS, {lens: state.lens, view: state.view});
    sortKey = null;
    for (const [key, [selector]] of Object.entries(SELECTS)) $(selector).value = state[key];
    $('#genre').value = ''; $('#family').value = ''; $('#chart').value = ''; $('#min-players').value = ''; $('#max-players').value = ''; $('#name-search').value = ''; $('#hide-spikes').checked = false; $('#starred').checked = false; $('#show-frozen').checked = false;
    render();
  });
  $('#copy-link').addEventListener('click', async event => {
    const button = event.currentTarget;
    try { await navigator.clipboard.writeText(location.href); button.textContent = 'Link copied'; } catch { button.textContent = 'Copy from address bar'; }
    setTimeout(() => { button.textContent = 'Copy link to this view'; }, 2000);
  });
  $('#export').addEventListener('click', exportCsv);
  $$('.show-hidden').forEach(box => box.addEventListener('change', () => { showHidden = box.checked; refreshAll(); }));
  $$('.unhide-all').forEach(button => button.addEventListener('click', () => {
    const count = hiddenCount();
    if (!hidden.size || !confirm(count ? `Show all ${format.format(count)} hidden ${plural(count, 'game')} again?` : 'Clear the list of hidden games?')) return;
    hidden.clear();
    storageSet(HIDDEN_KEY, []);
    refreshAll();
  }));
  $$('[data-view]').forEach(button => button.addEventListener('click', () => setView(button.dataset.view)));
  TREND_FILTERS.forEach(([id, label]) => {
    const button = element('button', 'chip', label);
    button.dataset.value = id;
    button.dataset.label = label;
    // A new filter starts folded, so an expanded list does not carry over to it.
    button.addEventListener('click', () => { trendFilter = id; showAllKeywords = false; renderTrends(); });
    $('#trend-filter').append(button);
  });
  columns.forEach(column => {
    const label = element('label', 'check');
    const box = element('input'); box.type = 'checkbox'; box.checked = visible.has(column.id);
    box.addEventListener('change', () => { if (box.checked) visible.add(column.id); else visible.delete(column.id); storageSet('columns', [...visible]); render(); });
    label.append(box, ` ${column.dynamic ? 'Period change' : column.label.charAt(0) + column.label.slice(1).toLowerCase()}`);
    $('#column-list').append(label);
  });
}
function families() {
  const select = $('#family');
  select.replaceChildren(element('option', '', 'Any'));
  select.firstChild.value = '';
  (data.families ?? []).forEach(family => { const option = element('option', '', family.phrase); option.value = family.phrase; select.append(option); });
  select.value = state.family;
}
function genres() {
  const select = $('#genre');
  const names = [...new Set(data.games.map(g => g.genre).filter(Boolean))].sort();
  select.replaceChildren(element('option', '', 'All genres'));
  select.firstChild.value = '';
  names.forEach(name => { const option = element('option', '', name); option.value = name; select.append(option); });
  select.value = state.genre;
}
function exportCsv() {
  const fields = [['name', g => g.name], ['game_id', g => g.game_id], ['url', g => `https://www.roblox.com/games/${g.game_id}`], ['score', g => g.score], ['rising_days', g => g.streak],
    ['players', g => g.players], ['peak_24h', g => g.peak_24h], [`change_${state.period}d_pct`, g => g.period?.pct?.toFixed(1)], [`change_${state.period}d_players`, g => g.period?.delta],
    ['baseline_under_floor', g => g.period?.bound], ['change_since_found', g => g.period?.sinceFound], ['change_baseline_date', g => g.period?.date], ['vs_market_pct', g => g.period?.vsMarket?.toFixed(1)], ['created', g => g.created], ['updated', g => g.updated], ['genre', g => g.genre],
    ['subgenre', g => g.subgenre], ['creator', g => g.creator], ['visits_per_day', g => g.visits_per_day], ['like_pct', g => g.like_pct], ['one_day_spike', g => g.spike],
    ['model_chance_double', g => g.chance_double], ['step_up', g => g.step_up], ['not_in_index', g => g.unlisted], ['public_by', g => g.public_by]];
  const cell = value => {
    let text = value == null ? '' : String(value);
    if (/^[=+\-@\t\r]/.test(text) && typeof value === 'string') text = `'${text}`; // Stops spreadsheets running a title as a formula.
    return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
  };
  const rows = [fields.map(f => f[0]).join(','), ...selection().rows.map(game => fields.map(f => cell(f[1](game))).join(','))];
  const link = element('a');
  link.href = URL.createObjectURL(new Blob([rows.join('\n')], {type: 'text/csv'}));
  link.download = `discovery-${state.lens}-${state.period}d.csv`;
  link.click();
  URL.revokeObjectURL(link.href);
}

async function fetchJson(name) {
  const response = await fetch(name, {cache: 'no-store', signal: AbortSignal.timeout(20000)});
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}
async function load() {
  try {
    // A tiny status check, so an open tab only downloads the large files when data changed.
    if (data && !demo) {
      const status = await fetchJson('status.json').catch(() => null);
      if (status?.latest_snapshot === data.latest_snapshot) { render(); return; }
    }
    const next = await fetchJson(demo ? 'demo.json' : 'data.json');
    if (!Array.isArray(next.games)) throw new Error('Invalid leaderboard response');
    const needsHistory = !peakHistory || peakHistory.latest_snapshot !== next.latest_snapshot;
    // The first trends fetch starts with the page; later ones follow each new collection.
    if (data) { loadTrends(); loadPicks(); }
    const firstData = !data;
    data = next;
    if (needsHistory) {
      try {
        peakHistory = await fetchJson(demo ? 'demo-history.json' : 'history.json');
        dateIndex = new Map(peakHistory.dates.map((date, i) => [date, i]));
      } catch { peakHistory = peakHistory ?? null; }
    }
    if (!backtest && !demo) { try { backtest = await fetchJson('backtest.json'); } catch {} }
    if (!modelReport && !demo) { try { modelReport = await fetchJson('model.json'); } catch {} }
    genres();
    families();
    renderTrust();
    renderLab();
    renderBlindSpot();
    renderModel();
    render();
    // Trends can arrive before the first snapshot; alerts then switch from day peaks to live players.
    if (firstData && trends) renderTrends();
  } catch (error) {
    if (data) render();
    $('#notice').hidden = false;
    $('#notice').classList.add('error');
    $('#notice').textContent = `Could not refresh the leaderboard (${error.message}). ${data ? 'Showing the last loaded snapshot.' : 'The first successful workflow run will publish the data.'} Retrying in 3 minutes.`;
    $('#freshness').textContent = 'Refresh unavailable';
    $('#status-dot').classList.add('stale');
    if (!data) { $('#result-count').textContent = 'Data unavailable'; const tr = element('tr'), td = element('td', 'empty', 'Waiting for collection data.'); tr.append(td); $('#rows').replaceChildren(tr); }
  }
}
theme();
readUrl();
controls();
showView();
load();
loadTrends();
loadPicks();
setInterval(load, 180000);
