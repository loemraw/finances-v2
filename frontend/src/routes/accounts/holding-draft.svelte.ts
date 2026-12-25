import { api, reasonFor, unwrap } from '$lib/api/client';
import { amountProblem, NUMBER_MESSAGE, parseAmount, withSide, type Side } from '$lib/input';
import { saveAsset, type Asset, type CreatedAsset } from './data';

export const NEW_ASSET = 'new';

/**
 * What someone has typed about a new holding, and what saving it has already created. Saving
 * again after a failure reuses that, so nothing is ever created twice.
 */
export class HoldingDraft {
	newName = $state('');
	newTicker = $state('');
	amount = $state('');
	price = $state('');
	side = $state<Side>('own');
	errors = $state<{ newName?: string; amount?: string; price?: string }>({});

	readonly currency: Asset;
	readonly assets: Asset[];
	readonly #prices: Map<number, string>;
	#choice = $state('');
	#createdAsset: CreatedAsset | null = null;
	#createdPrice: { id: number; assetId: number; rate: string } | null = null;

	constructor(currency: Asset, assets: Asset[], prices: Map<number, string>) {
		this.currency = currency;
		this.assets = assets;
		this.#prices = prices;
		const first = assets.find((asset) => asset.id === currency.id) ?? assets[0];
		this.choice = first ? String(first.id) : NEW_ASSET;
	}

	/** The id of the chosen asset, or NEW_ASSET. */
	get choice(): string {
		return this.#choice;
	}

	set choice(next: string) {
		// A new thing starts at one of it, and that count means nothing for anything else.
		if (next === NEW_ASSET) {
			this.amount = '1';
		} else if (this.#choice === NEW_ASSET) {
			this.amount = '';
		}
		this.#choice = next;
		this.price = this.#currentPrice ?? '';
		this.errors = {};
	}

	get isNew(): boolean {
		return this.#choice === NEW_ASSET;
	}

	get isCurrency(): boolean {
		return this.#choice === String(this.currency.id);
	}

	/** Whether saving has already stored something, even if it then failed. */
	get hasSavedPart(): boolean {
		return this.#createdAsset !== null || this.#createdPrice !== null;
	}

	/** Why saving failed. A price is shared, so say so if it was saved although `what` wasn't. */
	explain(err: unknown, what: 'account' | 'holding'): string {
		return this.#createdPrice === null
			? reasonFor(err)
			: `The price was saved, but the ${what} wasn't: ${reasonFor(err)}`;
	}

	get #currentPrice(): string | undefined {
		return this.isNew ? undefined : this.#prices.get(Number(this.#choice));
	}

	validate(): boolean {
		const price = this.price.trim();
		this.errors = {
			newName: this.isNew && !this.newName.trim() ? 'Enter what it is' : undefined,
			amount: amountProblem(this.amount),
			price: !this.isCurrency && price && parseAmount(price) === null ? NUMBER_MESSAGE : undefined
		};
		return !this.errors.newName && !this.errors.amount && !this.errors.price;
	}

	/** Store the asset and the price if needed, and return the holding to create. */
	async save(): Promise<{ asset_id: number; quantity: string }> {
		// Read everything first, so that typing while this runs changes nothing.
		const quantity = withSide(parseAmount(this.amount) ?? '', this.side);
		const typedPrice = this.isCurrency ? null : parseAmount(this.price);
		const rate = typedPrice === this.#currentPrice ? null : typedPrice;
		let assetId = Number(this.#choice);
		if (this.isNew) {
			const symbol = this.newTicker.trim().toUpperCase() || null;
			this.#createdAsset = await saveAsset(this.#createdAsset, this.newName.trim(), symbol);
			assetId = this.#createdAsset.id;
		}
		await this.#savePrice(assetId, rate);
		return { asset_id: assetId, quantity };
	}

	async #savePrice(assetId: number, rate: string | null): Promise<void> {
		const created = this.#createdPrice;
		if (created && (created.assetId !== assetId || created.rate !== rate)) {
			// It was corrected before the holding was saved, so the first one was never right.
			await unwrap(
				api.DELETE('/api/assets/{asset_id}/rates/{rate_id}', {
					params: { path: { asset_id: created.assetId, rate_id: created.id } }
				})
			);
			this.#createdPrice = null;
		}
		if (rate !== null && this.#createdPrice === null) {
			const { id } = await unwrap(
				api.POST('/api/assets/{asset_id}/rates', {
					params: { path: { asset_id: assetId } },
					body: { rate, quote_asset_id: this.currency.id, reason: 'Record asset rate' }
				})
			);
			this.#createdPrice = { id, assetId, rate };
		}
	}
}
