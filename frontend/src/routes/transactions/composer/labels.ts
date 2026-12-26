import { formatList } from '$lib/format';
import type { Label } from '$lib/ui';
import { isCategory } from './lines';
import { nameOf, write, type Names, type Reading } from '../data';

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
	const say = (line: number, text: string, dependsOnOthers: boolean) => {
		const before = said.get(line);
		said.set(line, {
			line,
			text: before ? `${before.text}, ${text}` : text,
			dependsOnOthers: dependsOnOthers || (before?.dependsOnOthers ?? false)
		});
	};

	if (review) {
		say(1, review === 'to_review' ? 'To review' : 'Reviewed', false);
	}
	for (const part of parts) {
		const amounts = formatList(part.amounts.map(write));
		if (part.line === 1) {
			// hledger adds what a sale gained if it isn't written.
			say(1, `adds ${amounts} for ${nameOf(part.account, names)}`, true);
		} else {
			say(part.line, describe(part, names, added), false);
			if (part.is_rest) {
				say(part.line, `takes the rest, ${amounts}`, true);
			}
		}
	}
	return [...said.values()];
}

/** Such as "Sapphire at Chase, a credit card" or "Food: Groceries, a category". */
function describe({ account, is_new: isNew }: Part, names: Names, added: string[]): string {
	const own = names.accounts.get(account);
	if (own) {
		return `${own.name}${own.bank ? ` at ${own.bank}` : ''}, ${KINDS[own.kind]}`;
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
