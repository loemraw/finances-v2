import { api, unwrap, type Schemas } from '$lib/api/client';
import { withBook, type Asset, type Failed, type Fetch, type Ready } from '$lib/books/book';
import { addDays, daysBetween, isDay, monthsBefore } from '$lib/days';
import { formatMoney, formatMonth, formatMonthName, formatRecentDate } from '$lib/format';
import { loadAccounts } from '../accounts/data';

export type Flow = Schemas['FlowOut'];
export type FlowNode = Schemas['FlowNodeOut'];
export type FlowPart = Schemas['FlowPartOut'];

export type PeriodKind = 'month' | 'quarter' | 'year' | 'days';

/** Both days are included. */
export interface Period {
	kind: PeriodKind;
	from: string;
	to: string;
}

export interface FlowData {
	/** Where the books are, which may not be the browser's. */
	today: string;
	period: Period;
	flow: Flow;
	main: string;
	assets: Asset[];
}

/** There is nothing to show without a main asset, or without an everyday account. */
export type FlowPage =
	| Ready<FlowData>
	| { state: 'no-main'; problem: string | null }
	| { state: 'no-everyday'; problem: string | null }
	| (Failed & {
			/** The address asks for a period that there isn't, so trying again is no use. */
			isNoPeriod?: boolean;
	  });

export function loadFlowPage(params: URLSearchParams, fetch?: Fetch): Promise<FlowPage> {
	return withBook<FlowPage>(fetch, async (loading) => {
		const { today, main, assets, problem } = await loading;
		if (main === null) {
			return { state: 'no-main', problem };
		}
		const period = readPeriod(params, today);
		if (period === null) {
			const reason = "The address asks for a period that there isn't.";
			return { state: 'failed', problem, reason, isNoPeriod: true };
		}
		const { from, to } = period;
		const [{ accounts }, flow] = await Promise.all([
			loadAccounts(fetch),
			unwrap(api.GET('/api/flow', { params: { query: { from, to } }, fetch }))
		]);
		if (!accounts.some((account) => account.everyday)) {
			return { state: 'no-everyday', problem };
		}
		return { state: 'ready', problem, today, period, flow, main, assets };
	});
}

export const KINDS: { value: PeriodKind; label: string }[] = [
	{ value: 'month', label: 'Month' },
	{ value: 'quarter', label: 'Quarter' },
	{ value: 'year', label: 'Year' },
	{ value: 'days', label: 'Other days…' }
];

const MONTHS = { month: 1, quarter: 3, year: 12 };

/** The month, quarter or year that a day is in. */
export function periodAround(kind: Exclude<PeriodKind, 'days'>, day: string): Period {
	const count = MONTHS[kind];
	const month = Number(day.slice(5, 7)) - 1;
	const from = monthsBefore(`${day.slice(0, 7)}-01`, month % count);
	return { kind, from, to: addDays(monthsBefore(from, -count), -1) };
}

/** What the address asks for, which is this month if it says nothing. */
function readPeriod(params: URLSearchParams, today: string): Period | null {
	const [from, to] = [params.get('from'), params.get('to')];
	if (from !== null || to !== null) {
		const isReal = from !== null && to !== null && isDay(from) && isDay(to) && from <= to;
		return isReal ? { kind: 'days', from, to } : null;
	}
	const [quarterOf, quarter] =
		/^(\d{4})-Q([1-4])$/.exec(params.get('quarter') ?? '')?.slice(1) ?? [];
	const day = params.has('quarter')
		? `${quarterOf}-${String(Number(quarter) * 3).padStart(2, '0')}-01`
		: params.has('year')
			? `${params.get('year')}-01-01`
			: params.has('month')
				? `${params.get('month')}-01`
				: today;
	const kind = params.has('quarter') ? 'quarter' : params.has('year') ? 'year' : 'month';
	// The books and hledger both go on beyond these, but nobody's money does.
	return isDay(day) && day >= '1000' && day < '9000' ? periodAround(kind, day) : null;
}

export function periodAddress({ kind, from, to }: Period): string {
	const year = from.slice(0, 4);
	const params: Record<PeriodKind, Record<string, string>> = {
		month: { month: from.slice(0, 7) },
		quarter: { quarter: `${year}-Q${Math.ceil(Number(from.slice(5, 7)) / 3)}` },
		year: { year },
		days: { from, to }
	};
	return `/cash-flow?${new URLSearchParams(params[kind])}`;
}

/** The period right after one, or the one before it. */
export function periodAfter(period: Period, count: 1 | -1): Period {
	const { kind, from, to } = period;
	if (kind === 'days') {
		const length = (daysBetween(from, to) + 1) * count;
		return { kind, from: addDays(from, length), to: addDays(to, length) };
	}
	return periodAround(kind, monthsBefore(from, -count * MONTHS[kind]));
}

/** Another kind of period, around what's shown now: today if that's in it, or its end. */
export function switchTo(kind: PeriodKind, { from, to }: Period, now: string): Period {
	return kind === 'days'
		? { kind, from, to }
		: periodAround(kind, from <= now && now <= to ? now : to);
}

export function isCurrent({ from, to }: Period, now: string): boolean {
	return from <= now && now <= to;
}

/** "December 2026", "October to December 2026", "2026", or "Dec 3 to Dec 20". */
export function periodTitle({ kind, from, to }: Period): string {
	if (kind === 'month') {
		return formatMonth(from.slice(0, 7));
	}
	if (kind === 'quarter') {
		return `${formatMonthName(from.slice(0, 7))} to ${formatMonth(to.slice(0, 7))}`;
	}
	if (kind === 'year') {
		return from.slice(0, 4);
	}
	return from === to
		? formatRecentDate(from)
		: `${formatRecentDate(from)} to ${formatRecentDate(to)}`;
}

/** The same in a sentence: "in December 2026", or "from Dec 3 to Dec 20". */
export function periodWords(period: Period): string {
	const { kind, from, to } = period;
	const word = kind === 'month' || kind === 'year' ? 'in' : from === to ? 'on' : 'from';
	return `${word} ${periodTitle(period)}`;
}

/** What a node comes to. What went out has a minus, which its size in the drawing hasn't. */
export function amountOf(node: FlowNode, flow: Flow, main: string): string {
	const wentOut =
		(node.column >= 2 && node.id !== 'left') ||
		// All of it goes on from the middle. With what was there, that's what went out.
		(node.column === 1 && flow.nodes.some(({ id }) => id === 'before'));
	return formatMoney(wentOut ? `-${node.value}` : node.value, main);
}

/** The same for what a category is made of. */
export function partName(part: FlowPart, node: FlowNode, flow: Flow): string {
	const name = fullName(node, flow);
	return part.label.startsWith(node.label)
		? `${name}${part.label.slice(node.label.length)}`
		: `${name}: ${part.label}`;
}

/** What a node is called by itself, away from its group. */
export function fullName(node: FlowNode, flow: Flow): string {
	const above = flow.links.find((link) => link.target === node.id)?.source;
	const group = flow.nodes.find((other) => other.id === above && other.column === 2);
	return group && !node.label.startsWith(group.label)
		? `${group.label}: ${node.label}`
		: node.label;
}

/** The figures in a few words, for when another period was chosen. */
export function sayFlow({ flow, period, main }: FlowData): string {
	const say = ({ value }: Flow['in']) => (value === null ? 'no price' : formatMoney(value, main));
	const figures = [
		`money in ${say(flow.in)}`,
		`money out ${say(flow.out)}`,
		`left over ${say(flow.left)}`
	];
	return `${periodTitle(period)}: ${figures.join(', ')}`;
}
