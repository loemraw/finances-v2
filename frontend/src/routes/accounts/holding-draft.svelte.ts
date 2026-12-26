import type { Asset } from '$lib/books/book';
import { NUMBER_MESSAGE, parseAmount, parseQuantity, quantityProblem, today } from '$lib/input';
import type { Holding, HoldingUpdate } from './data';

export const NEW_ASSET = 'new';

/** The choice of an asset. Marked, because an asset may be called "new" as well. */
export function choiceOf(symbol: string): string {
	return `asset ${symbol}`;
}

/** What someone has typed about a new holding. */
export class HoldingDraft {
	newName = $state('');
	newTicker = $state('');
	amount = $state('');
	price = $state('');
	errors = $state<{ choice?: string; newName?: string; amount?: string; price?: string }>({});

	readonly main: string | null;
	/** What the account doesn't hold yet. */
	readonly assets: Asset[];
	/** Without the main asset there is no sensible first choice. */
	readonly mustChoose: boolean;
	readonly #held: Holding[];
	#choice = $state('');

	constructor(main: string | null, assets: Asset[], held: Holding[]) {
		this.main = main;
		this.assets = assets.filter(({ symbol }) => !held.some(({ asset }) => asset === symbol));
		this.#held = held;
		this.mustChoose = !this.assets.some((asset) => asset.symbol === main);
		if (!this.mustChoose && main !== null) {
			this.choice = choiceOf(main);
		}
	}

	/** The choice of an asset, NEW_ASSET, or empty if nothing is chosen yet. */
	get choice(): string {
		return this.#choice;
	}

	set choice(next: string) {
		// A new thing starts at one of it, and that count means nothing for anything else.
		// Whatever was typed before anything was chosen was meant for what is chosen now.
		const isFirst = this.#choice === '';
		const keepsAmount = isFirst && this.amount.trim() !== '';
		const keepsPrice = isFirst && this.price.trim() !== '';
		if (next === NEW_ASSET && !keepsAmount) {
			this.amount = '1';
		} else if (this.#choice === NEW_ASSET) {
			this.amount = '';
		}
		this.#choice = next;
		if (!keepsPrice) {
			this.price = this.chosen?.price ?? '';
		}
		this.errors = {};
	}

	get isNew(): boolean {
		return this.#choice === NEW_ASSET;
	}

	get isMain(): boolean {
		return this.main !== null && this.#choice === choiceOf(this.main);
	}

	/** Whether a price can be given. That is always in the main asset. */
	get isPriced(): boolean {
		return this.main !== null && !this.isMain;
	}

	get chosen(): Asset | undefined {
		return this.assets.find((asset) => choiceOf(asset.symbol) === this.#choice);
	}

	/** What the books call the new thing: its ticker, or its name if it has none. */
	get #newSymbol(): string {
		return this.newTicker.trim().toUpperCase() || this.newName.trim();
	}

	#newProblem(): string | undefined {
		if (!this.newName.trim()) {
			return 'Enter what it is';
		}
		const symbol = this.#newSymbol.toLowerCase();
		return this.#held.some(({ asset }) => asset.toLowerCase() === symbol)
			? 'This account already has it. Update it instead'
			: undefined;
	}

	validate(): boolean {
		const price = this.price.trim();
		this.errors = {
			choice: this.#choice ? undefined : "Choose what's in it",
			newName: this.isNew ? this.#newProblem() : undefined,
			amount: quantityProblem(this.amount),
			price: this.isPriced && price && parseAmount(price) === null ? NUMBER_MESSAGE : undefined
		};
		return Object.values(this.errors).every((error) => error === undefined);
	}

	/** What to record, all in one save. What isn't recorded is left out. */
	values(): HoldingUpdate {
		const name = this.newName.trim();
		const typedPrice = this.isPriced ? parseAmount(this.price) : null;
		return {
			...(this.isNew
				? { asset: this.#newSymbol, asset_name: name === this.#newSymbol ? undefined : name }
				: { asset: this.chosen?.symbol ?? '' }),
			quantity: parseQuantity(this.amount) ?? undefined,
			price: typedPrice === (this.chosen?.price ?? null) ? undefined : (typedPrice ?? undefined),
			date: today()
		};
	}
}
