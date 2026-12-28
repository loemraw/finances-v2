import { api, reasonFor, unwrap, type Schemas } from '$lib/api/client';
import { withBook, type Asset, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { addDays, isDay, monthsBefore } from '$lib/days';
import { formatGain, formatList, formatQuantity, formatRecentDate } from '$lib/format';
import type { SelectGroup, SelectOption } from '$lib/ui';
import { loadAccounts, type Account } from '../accounts/data';
import { placeName } from '../budgets/data';

export type Change = Schemas['ChangesOut'];
export type Reason = Schemas['ReasonOut'];
export type PriceReason = Schemas['PriceReasonOut'];
export type Day = Schemas['DayOut'];
export type Later = Schemas['LaterOut'];

/** The address defaults to 30 days ending today, for all accounts. */
export interface Asked {
	since: string | null;
	until: string | null;
	of: string | null;
	period?: string | null;
}

/** One that can't be loaded doesn't keep the others from being shown. */
export type Part<T> = { value: T } | { reason: string };

export interface Dates {
	since: string;
	until: string;
}

export interface Selection extends Dates {
	of: string | null;
	period: Period;
}

export interface ChangesData extends Selection {
	/** Where the books are, which may not be the browser's. */
	today: string;
	change: Part<Change>;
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
		const since = isReal ? (asked.since ?? addDays(until, -30)) : '';
		if (!isReal || since >= until || until > today) {
			return { state: 'failed', problem, reason: NO_DAYS, isNothing: true };
		}
		const period = periodFor(since, until, asked.period);
		const [{ accounts }, change] = await Promise.all([
			loadAccounts(fetch),
			loadChange({ since, until, of }, fetch)
		]);
		return {
			state: 'ready',
			problem,
			today,
			since,
			until,
			of,
			period,
			change,
			main,
			assets,
			accounts
		};
	});
}

export async function loadChange(
	{ since, until, of }: Dates & { of: string | null },
	fetch?: Fetch
): Promise<Part<Change>> {
	try {
		const query = { from: since, to: until, account: of ?? undefined };
		return { value: await unwrap(api.GET('/api/changes', { params: { query }, fetch })) };
	} catch (error) {
		return { reason: reasonFor(error) };
	}
}

/** What the books said at the end of a day, if that isn't what they say now. */
export function loadLater(day: string): Promise<Later | null> {
	return unwrap(api.GET('/api/changes/later', { params: { query: { day } } }));
}

/** Where the part about what changed afterwards is on the page. */
export const AFTERWARDS = 'changed-afterwards';

export const OTHER = 'custom';
export const ONE_DAY = '1d';

const STEPS = [
	{ value: ONE_DAY, label: '1 day', from: (day: string) => addDays(day, -1) },
	{ value: '2d', label: '2 days', from: (day: string) => addDays(day, -2) },
	{ value: '1w', label: '1 week', from: (day: string) => addDays(day, -7) },
	{ value: '30d', label: '30 days', from: (day: string) => addDays(day, -30) },
	{ value: '90d', label: '90 days', from: (day: string) => addDays(day, -90) },
	{ value: '180d', label: '180 days', from: (day: string) => addDays(day, -180) },
	{ value: '1m', label: '1 month', from: (day: string) => monthsBefore(day, 1) },
	{ value: '3m', label: '3 months', from: (day: string) => monthsBefore(day, 3) },
	{ value: '1y', label: '1 year', from: (day: string) => monthsBefore(day, 12) }
] as const;

export type Period = (typeof STEPS)[number]['value'] | typeof OTHER;

export const periodOptions: SelectOption[] = [...STEPS, { value: OTHER, label: 'Custom' }];

/** A URL without a named period takes fixed lengths before calendar periods. */
export function stepOf(since: string, until: string): Period {
	return STEPS.find(({ from }) => from(until) === since)?.value ?? OTHER;
}

export function dayOfStep(id: string, until: string): string | null {
	return STEPS.find(({ value }) => value === id)?.from(until) ?? null;
}

export function periodFor(since: string, until: string, period?: string | null): Period {
	if (period === OTHER) {
		return OTHER;
	}
	return (
		STEPS.find(({ value, from }) => value === period && from(until) === since)?.value ??
		stepOf(since, until)
	);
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

/**
 * What to say about payees whose transactions are only partly about this account, such as a paycheck
 * of which some goes here. All the other parts are among the reasons.
 */
export function splitWords({ split }: Change['money']): string | null {
	if (split.length === 0) {
		return null;
	}
	const [was, its, it] = split.length === 1 ? ['was', 'its', 'it'] : ['were', 'their', 'they'];
	return (
		`${formatList(split)} ${was} split between several places. All of ${its} parts are listed, ` +
		`and together they add up to what ${it} changed here.`
	);
}

/** The dates remain legible when the window crosses a year. */
export function rangeWords(since: string, until: string): string {
	return `${formatRecentDate(since)} – ${formatRecentDate(until)}`;
}

export function periodWords(since: string, until: string): string {
	return addDays(since, 1) === until ? `on ${formatRecentDate(until)}` : rangeWords(since, until);
}

/** The answer to announce after a new selection. */
export function sayChange({ change, of, since, until, main, accounts }: ChangesData): string {
	if (!('value' in change)) {
		return '';
	}
	const { value } = change.value.change;
	const name = of === null ? 'Net worth' : placeName(of, accounts);
	const figure = value === null ? 'no price' : formatGain(value, main);
	return `${name}: ${figure} ${periodWords(since, until)}`;
}

export function signOf(amount: string | null): 'gain' | 'loss' | undefined {
	if (amount === null || !/[1-9]/.test(amount)) {
		return undefined;
	}
	return amount.startsWith('-') ? 'loss' : 'gain';
}

export function formatPercent(amount: string | null): string {
	if (amount === null) {
		return '—';
	}
	const sign = signOf(amount);
	const [whole, decimals = ''] = (sign ? amount : '0').split('.');
	return `${sign === 'gain' ? '+' : ''}${formatQuantity(whole ?? '0')}.${decimals.padEnd(2, '0')}%`;
}
