/**
 * Where money came from and went, according to the fake backend. A test says what a period looks
 * like, and this answers as the spec promises, without adding anything up.
 */

import {
	day,
	only,
	Refusal,
	today,
	type Answer,
	type FakeBackend,
	type Total
} from '../../accounts/testing/fake-backend';
import { NO_MAIN } from '../../budgets/testing/fake-budget';

export interface Part {
	label: string;
	value: string;
	query: string;
}

/** One place in the diagram. Its value has no sign, whichever way the money went. */
export interface Node {
	id: string;
	label: string;
	value: string;
	column: 0 | 1 | 2 | 3;
	query: string | null;
	/** What a category is made of, if it's more than one thing. */
	parts: Part[];
}

export interface Flow {
	in: Total;
	out: Total;
	left: Total;
	nodes: Node[];
	links: { source: string; target: string; value: string }[];
}

const nothing = (): Total => ({ value: '0', missing: [] });

/** Only what happened up to today counts, so a period that goes on is the same as one until today. */
export const untilToday = (to: string) => (to > today() ? today() : to);

export class FakeFlow {
	private periods = new Map<string, Flow>();

	constructor(private readonly backend: FakeBackend) {
		backend.serve([['GET', /^\/api\/flow$/, (query) => this.period(query)]]);
	}

	/** Says what happened from one day to another, both included. */
	between(from: string, to: string, says: Flow): void {
		this.periods.set(`${from} ${untilToday(to)}`, says);
	}

	private period(query: URLSearchParams): Answer {
		const asked = Object.fromEntries(query);
		only(asked, ['from', 'to']);
		if (this.backend.main === null) throw new Refusal(409, NO_MAIN);
		const [from, to] = [day(asked, 'from'), day(asked, 'to')];
		if (from > to) throw new Refusal(422, `${from} is after ${to}`);
		const says = this.backend.accounts.some((account) => account.everyday)
			? this.periods.get(`${from} ${untilToday(to)}`)
			: undefined;
		const empty = { in: nothing(), out: nothing(), left: nothing(), nodes: [], links: [] };
		return { status: 200, body: { from, to, ...(says ?? empty) } };
	}
}
