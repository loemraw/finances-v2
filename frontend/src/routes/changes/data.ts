import { api, ApiError, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { withBook, type Asset, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { addDays, daysBetween, isDay, monthsBefore } from '$lib/days';
import { formatGain, formatList, formatRecentDate } from '$lib/format';
import type { SelectGroup, SelectOption } from '$lib/ui';
import { loadAccounts, type Account } from '../accounts/data';
import { placeName } from '../budgets/data';

export type Change = Schemas['ChangesOut'];
export type Reason = Schemas['ReasonOut'];
export type PriceReason = Schemas['PriceReasonOut'];
export type Day = Schemas['DayOut'];
export type Later = Schemas['LaterOut'];

/** What the address says. Anything that's missing is the usual: the last two days, all accounts. */
export interface Asked {
	since: string | null;
	until: string | null;
	of: string | null;
}

/** One that can't be loaded doesn't keep the others from being shown. */
export type Part<T> = { value: T } | { reason: string };

export interface ChangesData {
	/** Where the books are, which may not be the browser's. */
	today: string;
	since: string;
	until: string;
	/** An account, or null for the net worth. */
	of: string | null;
	change: Part<Change>;
	/** Each day of the line, the latest first. */
	days: Part<Day[]>;
	main: string;
	assets: Asset[];
	accounts: Account[];
}

export type ChangesPage =
	| Ready<ChangesData>
	| { state: 'no-main'; problem: string | null }
	| (Failed & {
			/** The address asks for something that there isn't, so trying again is no use. */
			isNothing?: boolean;
	  });

/** The most days that the backend answers for at once. */
const MOST_DAYS = 370;

const NO_DAYS = 'The address asks for days that nothing can have changed between.';

export async function loadChangesPage(asked: Asked, fetch?: Fetch): Promise<ChangesPage> {
	const { of } = asked;
	return withBook<ChangesPage>(fetch, async (loading) => {
		const { today, main, assets, problem } = await loading;
		if (main === null) {
			return { state: 'no-main', problem };
		}
		const until = asked.until ?? today;
		const isReal = isDay(until) && (asked.since === null || isDay(asked.since));
		const since = isReal ? (asked.since ?? addDays(until, -2)) : '';
		if (!isReal || since >= until) {
			return { state: 'failed', problem, reason: NO_DAYS, isNothing: true };
		}
		const account = of ?? undefined;
		const inPeriod = { from: since, to: until, account };
		const inLine = { to: until, days: daysOfLine(since, until), account };
		const [{ accounts }, changing, asking] = await Promise.all([
			loadAccounts(fetch),
			settle(unwrap(api.GET('/api/changes', { params: { query: inPeriod }, fetch }))),
			settle(unwrap(api.GET('/api/changes/days', { params: { query: inLine }, fetch })))
		]);
		if ('error' in changing && 'error' in asking) {
			const { error } = changing;
			if (error instanceof ApiError && error.status === 422) {
				return { state: 'failed', problem, reason: error.message, isNothing: true };
			}
			throw error;
		}
		const change = 'error' in changing ? { reason: reasonFor(changing.error) } : changing;
		const days =
			'error' in asking ? { reason: reasonFor(asking.error) } : { value: asking.value.days };
		const period = { today, since, until, of };
		return { state: 'ready', problem, ...period, change, days, main, assets, accounts };
	});
}

function settle<T>(asked: Promise<T>): Promise<{ value: T } | { error: unknown }> {
	return asked.then(
		(value) => ({ value }),
		(error: unknown) => ({ error })
	);
}

/** The most days in "Day by day". */
export const LISTED = 30;

/** How many days the line has up to the last one: the period that's chosen, and at least a month. */
function daysOfLine(since: string, until: string): number {
	const month = monthsBefore(until, 1);
	const count = daysBetween(since < month ? since : month, until) + 1;
	return Math.min(Math.max(count, LISTED), MOST_DAYS);
}

/** What the books said at the end of a day, if that isn't what they say now. */
export function loadLater(day: string): Promise<Later | null> {
	return unwrap(api.GET('/api/changes/later', { params: { query: { day } } }));
}

/** Where the part about what changed afterwards is on the page. */
export const AFTERWARDS = 'changed-afterwards';

/** Another day than those that the picker knows. */
export const OTHER = 'other';

const STEPS: { id: string; ago: string; before: string; from: (until: string) => string }[] = [
	{ id: '1d', ago: 'Yesterday', before: 'The day before', from: (day) => addDays(day, -1) },
	{ id: '2d', ago: '2 days ago', before: '2 days before', from: (day) => addDays(day, -2) },
	{ id: '1w', ago: 'A week ago', before: 'A week before', from: (day) => addDays(day, -7) },
	{ id: '1m', ago: 'A month ago', before: 'A month before', from: (day) => monthsBefore(day, 1) },
	{
		id: '3m',
		ago: '3 months ago',
		before: '3 months before',
		from: (day) => monthsBefore(day, 3)
	},
	{ id: '1y', ago: 'A year ago', before: 'A year before', from: (day) => monthsBefore(day, 12) }
];

export function sinceOptions(until: string, today: string): SelectOption[] {
	const isToday = until === today;
	return [
		...STEPS.map(({ id, ago, before }) => ({ value: id, label: isToday ? ago : before })),
		{ value: OTHER, label: 'Another day…' }
	];
}

/** Which choice a day is. */
export function stepOf(since: string, until: string): string {
	return STEPS.find(({ from }) => from(until) === since)?.id ?? OTHER;
}

export function dayOfStep(id: string, until: string): string | null {
	return STEPS.find((step) => step.id === id)?.from(until) ?? null;
}

/** Where to start once another last day is chosen: as long before it as now, if that's a choice. */
export function sinceFor(next: string, since: string, until: string): string {
	return dayOfStep(stepOf(since, until), next) ?? (since < next ? since : addDays(next, -2));
}

export function ofOptions(accounts: Account[]): (SelectOption | SelectGroup)[] {
	const group = (label: string, isArchived: boolean) => ({
		label,
		options: accounts
			.filter((account) => (account.closed !== null) === isArchived)
			.map(({ id }) => ({ value: id, label: placeName(id, accounts) }))
	});
	return [
		{ value: '', label: 'Net worth' },
		...[group('Accounts', false), group('Archived', true)].filter(
			({ options }) => options.length > 0
		)
	];
}

/** What it was that brought money or took it. */
export function reasonName(
	{ kind, account }: Pick<Reason, 'kind' | 'account'>,
	accounts: Account[]
) {
	return kind === 'added'
		? account.replace(/^[^:]*:[^:]*/, 'Added accounts').replaceAll(/:(?=\S)/g, ': ')
		: placeName(account, accounts);
}

/** Whether prices did more than money, so that they come first. This is only about the order. */
export function isMostlyPrices({ money, prices }: Change): boolean {
	return Math.abs(Number(prices.total)) > Math.abs(Number(money.total));
}

/**
 * What to say about payees with reasons of both signs, such as a paycheck of which only a part went
 * to this account. All its other parts are among the reasons.
 */
export function splitWords(reasons: Reason[]): string | null {
	// The largest part is alone on its side, so its sign is the one of all of them together.
	const largest = [...reasons].sort(
		(a, b) => Math.abs(Number(b.effect)) - Math.abs(Number(a.effect))
	);
	const signs = new Map<string, boolean[]>();
	for (const { payees, effect } of largest) {
		for (const payee of payees) {
			signs.set(payee, [...(signs.get(payee) ?? []), effect.startsWith('-')]);
		}
	}
	const split = [...signs].filter(([, isOut]) => new Set(isOut).size > 1);
	if (split.length === 0) {
		return null;
	}
	const isOne = split.length === 1;
	const ways = new Set(split.map(([, isOut]) => (isOut[0] ? 'went out' : 'came in')));
	const names = formatList(split.map(([payee]) => payee));
	return (
		`${names} ${isOne ? 'was' : 'were'} split between several places. All of ` +
		`${isOne ? 'its' : 'their'} parts are listed, and together they're what ` +
		`${[...ways].sort().join(' or ')} here.`
	);
}

/** "since Dec 24", "on Dec 24" for a single day, or "from Dec 10 to Dec 12". */
export function periodWords(since: string, until: string, today: string): string {
	if (until === today) {
		return `since ${formatRecentDate(since)}`;
	}
	return addDays(since, 1) === until
		? `on ${formatRecentDate(until)}`
		: `from ${formatRecentDate(since)} to ${formatRecentDate(until)}`;
}

/** The answer in a few words: "Net worth: +$346.07 since Dec 24". */
export function sayChange({
	change,
	of,
	since,
	until,
	today,
	main,
	accounts
}: ChangesData): string {
	if (!('value' in change)) {
		return '';
	}
	const { value } = change.value.change;
	const name = of === null ? 'Net worth' : placeName(of, accounts);
	const figure = value === null ? 'no price' : formatGain(value, main);
	return `${name}: ${figure} ${periodWords(since, until, today)}`;
}
