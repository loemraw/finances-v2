import { reasonFor } from '$lib/api/client';
import { outcomeOf, readFailure } from '../transactions/data';
import { refreshAfter } from '../transactions/shown';
import { tellFailure, type Told } from '../transactions/unsaved.svelte';
import { saveTarget, size, type Line } from './data';

export const ONLY = 'only';

type Kind = 'save' | 'remove';

/** What's being saved, in words, such as "Groceries", "$600.00" and "from December on". */
interface Words {
	name: string;
	amount: string;
	months: string;
}

/**
 * A target that someone is setting. The page keeps it, because a refresh can move its line to the
 * other table, or take it away, and a form that's in the line is then made anew.
 */
export class TargetDraft {
	/** The line it's for, or null if that's chosen in the form. */
	readonly line: string | null;
	place = $state('');
	typed = $state('');
	when = $state(ONLY);
	readonly editing: boolean;
	errors = $state.raw<{ place?: string; amount?: string }>({});
	/** Why the last save failed. */
	failed = $state.raw<Told | null>(null);
	/** What's being saved, until the page shows it. */
	running = $state<Kind | null>(null);
	/** The next refresh shows it, so the form can close. */
	isSaved = false;
	/** The page with the form is gone. */
	isLeft = false;

	constructor(line: Line | null) {
		this.line = line?.id ?? null;
		this.editing = !!line?.target;
		if (line) {
			this.place = line.id;
		}
		if (line?.target) {
			this.typed = size(line.target.amount.quantity);
			this.when = line.target.only_month ? ONLY : 'on';
		}
	}

	/** Save it, or remove the target if the amount is null. */
	async send(month: string, amount: string | null, words: Words): Promise<void> {
		const { name, months } = words;
		this.running = amount === null ? 'remove' : 'save';
		this.failed = null;
		try {
			const signed = amount === null || amount === '0' ? amount : `-${amount}`;
			await saveTarget({ id: this.place, month, amount: signed, only_month: this.when === ONLY });
		} catch (err) {
			// Not `readFailure`'s own words: the backend says here what's in the way.
			const failure = { ...readFailure(err), reason: reasonFor(err) };
			const attempt = {
				title: `The budget for ${name}`,
				done: `${amount === null ? 'removed' : `set to ${words.amount}`} ${months}`
			};
			tellFailure(this.isLeft, attempt, failure, (told) => (this.failed = told));
			this.running = null;
			if (failure.isStale || failure.isUnclear) {
				void refreshAfter(outcomeOf(failure));
			}
			return;
		}
		this.isSaved = true;
		const text =
			amount === null
				? `Removed ${name} from your budget ${months}`
				: this.editing
					? `Changed the budget for ${name} to ${words.amount} ${months}`
					: `Added ${name} to your budget at ${words.amount} ${months}`;
		await refreshAfter({ text, isSaved: true });
	}
}
