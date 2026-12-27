import { formatList } from '$lib/format';
import type { Label } from '$lib/ui';
import { isCategory } from './lines';
import { nameOf, withBank, write, type Names, type Reading } from '../data';

type Part = Reading['parts'][number];

const KINDS = {
	checking: 'a checking account',
	savings: 'a savings account',
	credit_card: 'a credit card',
	loan: 'a loan',
	investments: 'an investment account',
	other: 'your own account'
};

/** What hledger understood, for the ends of the lines. `added` are categories to add with it. */
export function labelsFor({ review, parts }: Reading, names: Names, added: string[]): Label[] {
	const said = new Map<number, Label>();
	const at = (line: number): Label => {
		const label = said.get(line) ?? { line, text: '', rest: '', whole: [] };
		said.set(line, label);
		return label;
	};
	const add = (before: string, more: string) => (before ? `${before}, ${more}` : more);

	if (review) {
		at(1).text = review === 'to_review' ? 'To review' : 'Reviewed';
	}
	for (const part of parts) {
		const label = at(part.line);
		const amounts = part.amounts.map(write);
		if (part.line === 1) {
			// hledger adds what a sale gained if it isn't written.
			label.rest = add(
				label.rest,
				`adds ${formatList(amounts)} for ${nameOf(part.account, names)}`
			);
			label.whole.push(...amounts);
		} else {
			label.text = add(label.text, describe(part, names, added));
			if (part.is_rest) {
				label.rest = add(label.rest, `takes the rest, ${formatList(amounts)}`);
				label.whole.push(...amounts);
			}
		}
	}
	return [...said.values()];
}

/** Such as "Sapphire at Chase, a credit card" or "Food: Groceries, a category". */
function describe({ account, is_new: isNew }: Part, names: Names, added: string[]): string {
	const own = names.accounts.get(account);
	if (own) {
		return `${withBank(own)}, ${KINDS[own.kind]}`;
	}
	if (isNew && added.includes(account)) {
		return `${nameOf(account, names)}, a new category`;
	}
	if (isNew) {
		return isCategory(account)
			? `${nameOf(account, names)}, a category that isn't in your books`
			: `${account} isn't in your books`;
	}
	return isCategory(account) ? `${nameOf(account, names)}, a category` : nameOf(account, names);
}
