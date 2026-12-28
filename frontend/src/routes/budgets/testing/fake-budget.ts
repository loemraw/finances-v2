/**
 * The budget of the fake backend. A test says what happened in a month and which targets there
 * are, and this answers as the spec promises. It doesn't look at what accounts hold.
 */

import {
	compare,
	decimal,
	only,
	parseDecimal,
	printDecimal,
	Refusal,
	required,
	text,
	today,
	type Answer,
	type Body,
	type FakeBackend,
	type Total
} from '../../accounts/testing/fake-backend';

export interface Target {
	amount: { asset: string; quantity: string };
	value: Total;
	left: Total;
	only_month: boolean;
	by_hand: boolean;
}

export interface Line {
	id: string;
	direction: 'in' | 'out';
	actual: Total;
	target: Target | null;
	parts: { id: string; actual: Total }[];
	query: string;
}

/** What a target is from a month on, or for one month only. */
interface Rule {
	id: string;
	/** Signed as in transactions. */
	amount: string;
	from: string;
	/** Whether it is for `from` alone. */
	only_month: boolean;
	/** The first month it isn't for any more, and those left out before that. */
	until: string | null;
	except: string[];
	/** What is left according to the server, for a test that needs it to be something else. */
	left?: string;
	by_hand: boolean;
}

interface Happened {
	month: string;
	/** A category, or an account that isn't an everyday one. */
	id: string;
	/** Money out is negative. */
	amount: string;
	/** One without a price has no value. */
	asset: string;
}

/** What is said without a main asset. */
export const NO_MAIN = 'Choose your main asset first';

const isInside = (id: string, place: string) => id === place || id.startsWith(`${place}:`);
const size = (total: Total) => parseDecimal(total.value ?? '0');
const compareSizes = (a: bigint, b: bigint) => (a < b ? -1 : a > b ? 1 : 0);
const absolute = (value: bigint) => (value < 0n ? -value : value);

export class FakeBudget {
	private happened: Happened[] = [];
	private rules: Rule[] = [];
	private declared = new Set<string>();
	/** By month, what everyday accounts changed by that is in none of the figures. */
	private notShown = new Map<string, Total>();

	constructor(private readonly backend: FakeBackend) {
		backend.serve([
			['GET', /^\/api\/budget$/, (query) => this.month(query)],
			['PUT', /^\/api\/budget\/target$/, (_, body) => this.set(body)],
			['PATCH', /^\/api\/account$/, (query, body) => this.expectShowable(query, body)]
		]);
	}

	// Setting up a scenario, and looking at the books

	/** Adds categories, or anything else a target can be set on, in which nothing happened. */
	declare(...ids: string[]): void {
		for (const id of ids) this.declared.add(id);
	}

	/** Has money come in or go out, with a minus sign. `Equity:Unexplained changes` isn't a line. */
	spend(month: string, amounts: Record<string, string>, asset = 'USD'): void {
		for (const [id, amount] of Object.entries(amounts)) {
			this.happened.push({ month, id, amount, asset });
			if (!id.startsWith('Equity:')) this.declared.add(id);
		}
	}

	/** Has something written by hand change everyday accounts in a way that no figure shows. */
	leaveOut(month: string, value: string | null, missing: string[] = []): void {
		this.notShown.set(month, { value, missing });
	}

	addTarget(id: string, amount: string, from: string, how: Partial<Rule> = {}): void {
		this.declared.add(id);
		const usual = { only_month: false, until: null, except: [], by_hand: false };
		this.rules.push({ id, amount, from, ...usual, ...how });
	}

	/** The target of something in a month. */
	target(id: string, month: string): Rule | undefined {
		const isFor = ({ from, only_month, until, except }: Rule) =>
			only_month
				? from === month
				: from <= month && (until === null || month < until) && !except.includes(month);
		const rules = this.rules.filter((rule) => rule.id === id && isFor(rule));
		return rules.find((rule) => rule.only_month) ?? rules[0];
	}

	/** How a line's transactions are searched for, with characters that an address has to encode. */
	queryOf(id: string, month: string): string {
		return `date:${month} any:"acct:^${id}(:|$)" & +`;
	}

	// Answering

	/** The category an account is shown under, if it is. */
	private underOf(id: string): string | null {
		return this.backend.accounts.find((account) => account.id === id)?.budget_under ?? null;
	}

	/** Whether it is an everyday account, which can become one after it got a target. */
	private isEveryday(id: string): boolean {
		return this.backend.accounts.some((account) => account.id === id && account.everyday);
	}

	/** Everything a target can be set on, with the categories that are only a level. */
	private get targetable(): string[] {
		const all = [...this.declared].flatMap((id) => {
			if (this.isEveryday(id)) return [];
			if (!/^(Income|Expenses):/.test(id)) return this.underOf(id) === null ? [id] : [];
			const levels = id.split(':');
			return levels.slice(1).map((_, index) => levels.slice(0, index + 2).join(':'));
		});
		return [...new Set(all)].sort(compare);
	}

	/** Refuses to show an account where it can't be, and leaves the rest to the accounts. */
	private expectShowable(query: URLSearchParams, { budget_under }: Body): null {
		if (typeof budget_under !== 'string') return null;
		if (!this.targetable.includes(budget_under)) {
			throw new Refusal(422, `${budget_under} is not a category`);
		}
		if (this.rules.some((rule) => rule.id === query.get('id'))) {
			throw new Refusal(409, 'It has a target of its own');
		}
		return null;
	}

	private read(month: unknown): string {
		if (typeof month !== 'string' || !/^\d{4}-(0[1-9]|1[0-2])$/.test(month)) {
			throw new Refusal(422, `${String(month)} is not a month`);
		}
		return month;
	}

	private total(some: Happened[]): Total {
		const missing = some.filter((one) => one.asset !== this.backend.main);
		const valued = some.filter((one) => one.asset === this.backend.main);
		const sum = valued.reduce((total, one) => total + parseDecimal(one.amount), 0n);
		const isKnown = valued.length > 0 || missing.length === 0;
		return {
			value: isKnown ? printDecimal(sum) : null,
			missing: [...new Set(missing.map((one) => one.asset))].sort(compare)
		};
	}

	/** Where something is in the budget: under a category, for an account that is shown there. */
	private placeOf(id: string): string {
		const under = this.underOf(id);
		return under === null ? id : `${under}:${id}`;
	}

	private month(query: URLSearchParams): Answer {
		only(Object.fromEntries(query), ['month']);
		const current = (this.backend.serverDay ?? today()).slice(0, 7);
		const month = this.read(query.get('month') ?? current);
		if (this.backend.main === null) throw new Refusal(409, NO_MAIN);

		const all = this.happened.filter((one) => one.month === month && !this.isEveryday(one.id));
		const counted = all.filter((one) => !one.id.startsWith('Equity:'));
		const unexplained = all.filter((one) => one.id === 'Equity:Unexplained changes');
		const places = [...new Set(counted.map((one) => one.id))].map((id) => {
			const some = counted.filter((one) => one.id === id);
			return { some, total: this.total(some) };
		});
		const sideOf = (isIn: boolean) =>
			places.filter(({ total }) => size(total) > 0n === isIn).flatMap(({ some }) => some);
		const lines = this.lines(month, counted);
		return {
			status: 200,
			body: {
				month,
				in: this.total(sideOf(true)),
				out: this.total(sideOf(false)),
				left: this.total(counted),
				unexplained: this.total(unexplained),
				not_shown: this.notShown.get(month) ?? null,
				unexplained_query: this.queryOf('Equity:Unexplained changes', month),
				lines,
				spending: this.spending(month, lines),
				targetable: this.targetable
			}
		};
	}

	/** A page test can supply the daily readout. Otherwise all payments fall on day one. */
	daily = new Map<number, string>();

	private spending(month: string, lines: Line[]) {
		const day = this.backend.serverDay ?? today();
		const choices = this.targetable.filter((id) => !id.startsWith('Income:'));
		const eligible = choices.filter(
			(id) => !lines.some((line) => line.target && (isInside(id, line.id) || isInside(line.id, id)))
		);
		const reverse = (total: Total): Total => ({
			value: total.value === null ? null : printDecimal(-size(total)),
			missing: total.missing
		});
		const sum = (totals: Total[]): Total => ({
			value:
				totals.length && totals.every((total) => total.value === null)
					? null
					: printDecimal(totals.reduce((acc, total) => acc + size(total), 0n)),
			missing: [...new Set(totals.flatMap((total) => total.missing))]
		});
		const included = lines.flatMap(({ id, target, actual }) =>
			target && choices.includes(id) && size(target.value) <= 0n
				? [
						{
							id,
							budgeted: reverse(target.value),
							spent: reverse(actual),
							remaining: target.left.missing.length ? null : reverse(target.left)
						}
					]
				: []
		);
		const outside = lines
			.filter(
				({ id, target, actual }) =>
					!target && !id.startsWith('Income:') && (id.startsWith('Expenses:') || size(actual) < 0n)
			)
			.map(({ id, actual }) => ({ id, budgeted: null, spent: reverse(actual), remaining: null }));
		const budgeted = sum(included.map((row) => row.budgeted));
		const spent = sum(included.map((row) => row.spent));
		const complete = !spent.missing.length && !budgeted.missing.length;
		const remaining = complete ? sum(included.map((row) => row.remaining!)) : null;
		const first = new Date(`${month}-01`);
		const length = new Date(
			Date.UTC(first.getUTCFullYear(), first.getUTCMonth() + 1, 0)
		).getUTCDate();
		const cent = parseDecimal('0.01');
		const divisor = BigInt(length) * cent;
		const days = complete
			? Array.from({ length }, (_, index) => {
					const date = `${month}-${String(index + 1).padStart(2, '0')}`;
					const pace = printDecimal(
						((size(budgeted) * BigInt(index + 1) + divisor / 2n) / divisor) * cent
					);
					return {
						date,
						spent: date > day ? null : (this.daily.get(index + 1) ?? spent.value),
						pace
					};
				})
			: null;
		return {
			today: day,
			included,
			outside,
			eligible,
			outside_spent: sum(outside.map((row) => row.spent)),
			summary: included.length ? { budgeted, spent, remaining, days } : null
		};
	}

	private lines(month: string, counted: Happened[]): Line[] {
		const withTarget = [...this.declared].filter((id) => this.target(id, month));
		const holders = this.backend.accounts.flatMap((account) => account.budget_under ?? []);
		const lineOf = (id: string) => {
			const place = this.placeOf(id);
			const around = [...withTarget, ...holders].find((other) => isInside(place, other));
			return around ?? id;
		};
		const ids = new Set([...withTarget, ...counted.map((one) => lineOf(one.id))]);
		const lines = [...ids].map((id): Line => {
			const some = counted.filter((one) => lineOf(one.id) === id);
			const parts = [...new Set(some.map((one) => one.id))];
			const actual = this.total(some);
			const rule = this.target(id, month);
			const says = [parseDecimal(rule?.amount ?? '0'), size(actual)].find((n) => n !== 0n);
			const isIn = says === undefined ? id.startsWith('Income:') : says > 0n;
			return {
				id,
				actual,
				direction: isIn ? 'in' : 'out',
				target: rule ? this.targetOf(rule, actual) : null,
				parts:
					parts.length === 1 && parts[0] === id
						? []
						: parts.map((part) => ({
								id: part,
								actual: this.total(some.filter((one) => one.id === part))
							})),
				query: this.queryOf(id, month)
			};
		});
		const weight = ({ target, actual }: Line) => absolute(size(target ? target.value : actual));
		return lines.sort(
			(a, b) =>
				Number(a.target === null) - Number(b.target === null) ||
				Number(a.direction === 'in') - Number(b.direction === 'in') ||
				compareSizes(weight(b), weight(a)) ||
				compare(a.id, b.id)
		);
	}

	private targetOf({ amount, only_month, by_hand, left }: Rule, actual: Total): Target {
		const rest = printDecimal(parseDecimal(amount) - size(actual));
		return {
			amount: { asset: this.backend.main!, quantity: amount },
			value: { value: amount, missing: [] },
			left: { value: actual.value && (left ?? rest), missing: actual.missing },
			...{ only_month, by_hand }
		};
	}

	private set(body: Body): Answer {
		only(body, ['id', 'month', 'amount', 'only_month']);
		const id = required(body, 'id');
		const month = this.read(text(body, 'month'));
		const { only_month } = body;
		if (typeof only_month !== 'boolean') throw new Refusal(422, 'only_month must be given');
		if (body.amount === undefined) throw new Refusal(422, 'amount must be given');
		const amount = body.amount === null ? null : decimal(body, 'amount');
		// One that's there can always be removed, whatever has become of what it's for.
		const isRemoval = amount === null && this.rules.some((rule) => rule.id === id);
		const under = isRemoval ? null : this.underOf(id);
		if (under !== null) throw new Refusal(409, `${id} is shown under ${under}`);
		if (!isRemoval && !this.targetable.includes(id))
			throw new Refusal(422, `There is nothing called ${id}`);
		const inTheWay = [...this.declared].find(
			(other) =>
				other !== id &&
				(isInside(other, id) || isInside(id, other)) &&
				this.target(other, month) !== undefined
		);
		if (amount !== null && inTheWay) throw new Refusal(409, `${inTheWay} has a target already`);
		if (this.target(id, month)?.by_hand) throw new Refusal(409, 'It was set in budget.journal');
		return this.backend.write(`Set the target for ${id}`, () => {
			const mine = this.rules.filter((rule) => rule.id === id && !rule.by_hand);
			const longer = mine.filter((rule) => !rule.only_month);
			const gone = mine.filter((rule) => rule.only_month && rule.from === month);
			if (only_month) for (const rule of longer) rule.except = [...rule.except, month];
			else {
				for (const rule of longer) rule.until = month;
				gone.push(...longer.filter((rule) => rule.from >= month));
			}
			this.rules = this.rules.filter((rule) => !gone.includes(rule));
			if (amount !== null) this.addTarget(id, amount, month, { only_month });
			return { status: 204 };
		});
	}
}
