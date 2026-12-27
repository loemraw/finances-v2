<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import {
		formatDate,
		formatList,
		formatMoney,
		formatPrice,
		formatQuantity,
		formatRecentDate
	} from '$lib/format';
	import { accountAddress, changesAddress, searchAddress } from '$lib/navigation';
	import { Button, Figure, LinkButton, Notice, PageHeader, Reason, Table } from '$lib/ui';
	import AddHoldingForm from './AddHoldingForm.svelte';
	import {
		assetName,
		isZero,
		loadRegister,
		type BankSays,
		type Holding,
		type RegisterEntry
	} from './data';
	import History from './History.svelte';
	import { HoldingDraft } from './holding-draft.svelte';
	import {
		loadAccountPage,
		loadHistory,
		type AccountData,
		type AccountPage,
		type HoldingHistory
	} from './pages';
	import UpdateForm from './UpdateForm.svelte';

	interface Props {
		/** What the page shows first. It refreshes itself after a save. */
		initial: AccountData;
		/** The holding to start updating, which a link to add its price asks for. */
		asked: string | null;
		/** A refresh found that there is no account to show any more. */
		onreplaced: (next: AccountPage) => void;
	}

	interface Status {
		at: 'holdings' | 'history';
		/** What was saved, or null if the open form says it. */
		text: (() => string) | null;
		/** What to say instead while the page is stale. */
		stale: string;
	}

	let { initial, asked, onreplaced }: Props = $props();

	let loaded = $state.raw<AccountData>(untrack(() => initial));
	let actionError = $state<string | null>(null);
	let status = $state.raw<Status | null>(null);
	/**
	 * The load after a save failed, so the page may still show the figures from before it. Nothing
	 * new can start from those until a load works.
	 */
	let isStale = $state(false);
	let openForm = $state.raw<
		| { kind: 'update'; asset: string; startOnPrice: boolean; said?: BankSays }
		| { kind: 'add' }
		| null
	>(null);
	let draft = $state.raw<HoldingDraft | null>(null);
	/** The asset chosen in the history, whose entries may still be on their way. */
	let chosen = $state(untrack(() => initial.history?.asset ?? null));
	let showEmpty = $state(false);
	let body: HTMLElement | undefined = $state();
	/** While something is being saved, nothing else on the page can start. */
	let busy = $state(false);
	let latestRefresh = 0;
	let latestChoice = 0;
	let isGone = false;

	const account = $derived(loaded.account);
	const main = $derived(loaded.book.main);
	const isArchived = $derived(account.closed !== null);
	const empty = $derived(account.holdings.filter((h) => isZero(h.quantity)));
	const hidesEmpty = $derived(empty.length > 0 && empty.length < account.holdings.length);
	const shown = $derived(
		account.holdings.filter((h) => !hidesEmpty || showEmpty || !isZero(h.quantity))
	);
	const updating = $derived.by(() => {
		const form = openForm;
		return form?.kind === 'update'
			? (account.holdings.find((h) => h.asset === form.asset) ?? nothingOf(form.asset))
			: undefined;
	});

	/** A bank can say that there is something that the account has never held. */
	const nothingOf = (asset: string): Holding => ({
		asset,
		quantity: '0',
		price: null,
		price_date: null,
		value: null
	});
	const money = (amount: string) => formatMoney(amount, main);
	const count = (n: number) => `${n} empty ${n === 1 ? 'holding' : 'holdings'}`;
	const nameOf = (asset: string) => assetName(asset, loaded.book.assets);

	/** Get the page's data again after a save, keeping what is shown until it arrives. */
	async function refresh(historyOf = chosen) {
		const thisRefresh = ++latestRefresh;
		const thisChoice = ++latestChoice;
		const next = await loadAccountPage(account.id, historyOf);
		if (isGone || thisRefresh !== latestRefresh) {
			return;
		}
		if (next.state === 'failed') {
			isStale = true;
			if (thisChoice === latestChoice) {
				loaded = { ...loaded, history: keepEntries(chosen) };
			}
		} else if (next.state !== 'ready') {
			onreplaced(next);
		} else if (thisChoice !== latestChoice) {
			// Another holding has been chosen since, and its entries come separately.
			isStale = false;
			loaded = { ...next, history: loaded.history };
		} else {
			chosen = next.history?.asset ?? null;
			isStale = next.history?.problem != null;
			loaded = isStale ? { ...next, history: keepEntries(chosen) } : next;
		}
	}

	/** The entries already shown, if they are this holding's. Another's must not stand under its name. */
	function keepEntries(asset: string | null): HoldingHistory | null {
		return loaded.history?.asset === asset || asset === null
			? loaded.history
			: { asset, entries: null, next: null, problem: null };
	}

	/** Show another holding's history, keeping the entries that are shown until it arrives. */
	async function choose(asset: string): Promise<void> {
		if (asset === chosen && loaded.history?.entries) {
			return;
		}
		chosen = asset;
		const thisChoice = ++latestChoice;
		const history = await loadHistory(account.id, asset);
		if (!isGone && thisChoice === latestChoice) {
			loaded = { ...loaded, history };
		}
	}

	/** Add the entries before the ones that are shown. Raises if they can't be loaded. */
	async function showOlder(): Promise<void> {
		const { history } = loaded;
		if (!history?.entries || history.next === null) {
			return;
		}
		const thisChoice = latestChoice;
		const { entries, next } = await loadRegister(account.id, history.asset, history.next);
		if (!isGone && thisChoice === latestChoice) {
			loaded = {
				...loaded,
				history: { ...history, entries: [...history.entries, ...entries], next }
			};
		}
	}

	async function focusOn(...selectors: string[]) {
		await tick();
		selectors
			.map((selector) => body?.querySelector<HTMLElement>(selector))
			.find((element) => element && !element.matches(':disabled'))
			?.focus();
	}

	/** Forget the last result, unless the page still shows figures from before it. */
	function clearStatus() {
		if (!isStale) {
			status = null;
		}
	}

	/** Refresh the page after a save, and say what was saved. */
	async function report(result: Status, historyOf?: string) {
		await refresh(historyOf);
		status = result;
	}

	async function refreshAgain() {
		await refresh();
		if (!isStale) {
			// The button that was pressed is gone.
			await focusOn('[data-result]', 'form :is(input, select)', 'h1');
		}
	}

	function openUpdate(holding: Holding) {
		if (openForm?.kind === 'update' && openForm.asset === holding.asset && !openForm.said) {
			void focusOn('form input');
			return;
		}
		clearStatus();
		void choose(holding.asset);
		openForm = { kind: 'update', asset: holding.asset, startOnPrice: false };
	}

	/** Update the holding with what the bank says, to look at before it's saved. */
	function openSaid(said: BankSays) {
		const { asset } = said.balance;
		if (openForm?.kind === 'update' && openForm.said) {
			void focusOn('form input');
			return;
		}
		clearStatus();
		if (account.holdings.some((holding) => holding.asset === asset)) {
			void choose(asset);
		}
		openForm = { kind: 'update', asset, startOnPrice: false, said };
	}

	function openAdd() {
		if (openForm?.kind === 'add') {
			void focusOn('form select');
			return;
		}
		draft = new HoldingDraft(main, loaded.book.assets, account.holdings);
		clearStatus();
		openForm = { kind: 'add' };
	}

	/** Open the form that the page starts with: the one its address asks for, or the first holding's. */
	function openFirst() {
		const holding = account.holdings.find((h) => h.asset === asked);
		if (isArchived) {
			return;
		}
		if (holding) {
			openForm = { kind: 'update', asset: holding.asset, startOnPrice: holding.price === null };
		} else if (account.holdings.length === 0 && !account.bank_says && !account.bank_problem) {
			openAdd();
		}
	}

	/** Close the open form and return to the button that opened it. */
	async function closeForm() {
		const opener = openForm;
		openForm = null;
		busy = false;
		if (opener?.kind === 'update') {
			// Emptying a holding can hide its button.
			await focusOn(
				`[data-update="${CSS.escape(opener.asset)}"]`,
				'[data-result]',
				'[data-toggle-empty]',
				'h1'
			);
		} else {
			await focusOn('[data-add-holding]', '[data-result]', 'h1');
		}
	}

	async function finishUpdate(asset: string, saved: { day: string; newer: boolean }) {
		const savedFor = `Saved for ${formatDate(saved.day)}`;
		const result: Status = {
			at: 'holdings',
			text: () => `${savedFor}.${saved.newer ? ' The newer figure stays current.' : ''}`,
			stale: `${savedFor}, but the page couldn't refresh.`
		};
		await report(result, asset);
		await closeForm();
	}

	async function finishAdd(asset: string) {
		const result: Status = {
			at: 'holdings',
			text: () => `Added ${asset}.`,
			stale: `Saved. ${asset} was added, but the page couldn't refresh.`
		};
		await report(result, asset);
		draft = null;
		await closeForm();
	}

	async function finishDelete(entry: RegisterEntry) {
		const date = formatDate(entry.date);
		const result: Status = {
			at: 'history',
			text: () => `Deleted the entry for ${date}.`,
			stale: `Saved. The entry for ${date} was deleted, but the page couldn't refresh.`
		};
		await report(result);
		// An open form would still show the figure from before.
		openForm = null;
		const { history } = loaded;
		if (isStale && history?.entries) {
			const entries = history.entries.filter((e) => e.id !== entry.id);
			loaded = { ...loaded, history: { ...history, entries } };
		}
		if (account.holdings.length === 0) {
			// The history went away with the last entry.
			status = { ...result, at: 'holdings' };
			busy = false;
			await focusOn('[data-result]');
		}
	}

	async function unarchive() {
		if (busy) {
			return;
		}
		busy = true;
		actionError = null;
		try {
			const active = await unwrap(
				api.PATCH('/api/account', {
					params: { query: { id: account.id } },
					body: { closed: null }
				})
			);
			if (isGone) {
				return;
			}
			await report({
				at: 'holdings',
				text: () => 'This account is no longer archived.',
				stale: "Saved. This account is no longer archived, but the page couldn't refresh."
			});
			if (isStale) {
				loaded = { ...loaded, account: active };
			}
			busy = false;
			await focusOn('[data-add-holding]', '[data-result]', 'h1');
		} catch (err) {
			actionError = reasonFor(err);
			busy = false;
		}
	}

	onDestroy(() => {
		isGone = true;
	});

	untrack(openFirst);
</script>

{#snippet result(at: Status['at'])}
	{#if status?.at === at && (isStale || status.text)}
		<div class={at === 'holdings' ? 'ui-section' : undefined} tabindex="-1" data-result>
			<Notice tone="status">
				{#if isStale}
					<div class="ui-stack ui-stack--sm">
						<p>{status.stale} The figures shown may be from before.</p>
						<div><Button disabled={busy} onclick={refreshAgain}>Try again</Button></div>
					</div>
				{:else}
					{status.text?.()}
				{/if}
			</Notice>
		</div>
	{/if}
{/snippet}

<div bind:this={body}>
	<PageHeader title={account.name} lead={[account.bank, account.last4].filter(Boolean).join(' ')}>
		{#snippet actions()}
			<LinkButton href={searchAddress(loaded.search)}>All activity</LinkButton>
			{#if !isArchived}
				<Button
					data-add-holding
					disabled={busy || isStale}
					aria-expanded={openForm?.kind === 'add' ? 'true' : undefined}
					onclick={openAdd}
				>
					Add holding
				</Button>
				<LinkButton href="{accountAddress(account.id)}/edit" disabled={busy}
					>Edit account</LinkButton
				>
			{/if}
		{/snippet}
	</PageHeader>

	<BooksProblem problem={loaded.book.problem} />

	{#if isArchived}
		<div class="ui-section">
			<Notice>
				<div class="ui-stack ui-stack--sm">
					<p>This account is archived, so it doesn't count in net worth.</p>
					<div><Button onclick={unarchive}>Unarchive</Button></div>
				</div>
			</Notice>
			{#if actionError}
				<Notice tone="error"><Reason reason={actionError} /></Notice>
			{/if}
		</div>
	{/if}

	{#if main !== null && account.holdings.length > 0}
		{@const { value, missing } = account.total}
		<Figure
			label="Value"
			value={value === null ? 'No price' : money(value)}
			tone={value === null ? 'warning' : 'neutral'}
		>
			{#if value !== null && missing.length > 0}
				<p>
					Leaves out {formatList(missing.map(nameOf))}, because {missing.length === 1
						? 'it has'
						: 'they have'} no price.
				</p>
			{/if}
			<p><a href={changesAddress({ of: account.id })}>What changed</a></p>
		</Figure>
	{:else if main !== null}
		<div class="ui-section">
			<p><a class="ui-inline-link" href={changesAddress({ of: account.id })}>What changed</a></p>
		</div>
	{/if}

	{#if account.bank_problem && !isArchived}
		<div class="ui-section">
			<Notice>
				<p>{account.bank_problem.message}</p>
				<a class="ui-inline-link" href="/banks">Banks</a>
			</Notice>
		</div>
	{/if}

	{#if account.bank_says?.differs && !isArchived}
		{@const said = account.bank_says}
		<div class="ui-section">
			<Notice>
				<div class="ui-stack ui-stack--sm">
					<p>
						The bank has {formatQuantity(said.balance.quantity, said.balance.asset)}
						{said.balance.asset} as of {formatRecentDate(said.date)}
					</p>
					<div>
						<Button disabled={busy || isStale} onclick={() => openSaid(said)}>Record it</Button>
					</div>
				</div>
			</Notice>
		</div>
	{/if}

	{@render result('holdings')}

	{#if account.holdings.length === 0}
		<p>Nothing in this account yet.</p>
	{:else}
		<Table label="Holdings" class="ui-table--holdings">
			<thead>
				<tr>
					<th scope="col" data-fold="main">Holding</th>
					<th scope="col" class="ui-table__number" data-fold={main === null ? 'figure' : 'hide'}>
						Quantity
					</th>
					{#if main !== null}
						<th scope="col" class="ui-table__number" data-fold="hide">Price</th>
						<th scope="col" class="ui-table__number" data-fold="figure">Value</th>
					{/if}
					<td data-fold="hide"></td>
				</tr>
			</thead>
			<tbody>
				{#each shown as holding (holding.asset)}
					{@const { asset, quantity, price, value } = holding}
					{@const name = nameOf(asset)}
					<tr>
						<th scope="row" data-fold="main">
							{name}
							{#if name !== asset}
								<span class="ui-table__aside">{asset}</span>
							{/if}
						</th>
						<td
							class="ui-table__number ui-table__quantity"
							data-fold={main === null ? 'figure' : 'detail'}
							data-unit={name === asset ? undefined : asset}
						>
							{formatQuantity(quantity, asset)}
						</td>
						{#if main !== null}
							{#if price !== null}
								<td class="ui-table__number ui-table__price" data-fold="detail">
									{formatPrice(price, main)}
								</td>
							{:else if asset === main || isZero(quantity)}
								<td class="ui-table__number" data-fold="hide"></td>
							{:else}
								<td class="ui-table__number" data-fold={value === null ? 'figure' : 'detail'}>
									<span class="ui-table__warning">No price</span>
								</td>
							{/if}
							{#if value !== null}
								<td class="ui-table__number" data-fold="figure">{money(value)}</td>
							{:else}
								<td class="ui-table__number" data-fold="hide">—</td>
							{/if}
						{/if}
						<td class="ui-table__action" data-fold="action">
							{#if !isArchived}
								<Button
									aria-label="Update {asset}"
									aria-expanded={updating?.asset === asset ? 'true' : undefined}
									data-update={asset}
									disabled={busy || isStale}
									onclick={() => openUpdate(holding)}
								>
									Update
								</Button>
							{/if}
						</td>
					</tr>
				{/each}
			</tbody>
		</Table>
	{/if}

	{#if updating && openForm?.kind === 'update'}
		{#key openForm}
			<UpdateForm
				accountId={account.id}
				holding={updating}
				{main}
				startOnPrice={openForm.startOnPrice}
				said={openForm.said && {
					quantity: openForm.said.balance.quantity,
					day: openForm.said.date
				}}
				bind:busy
				onsaved={(saved) => updating && finishUpdate(updating.asset, saved)}
				oncancel={closeForm}
			/>
		{/key}
	{:else if openForm?.kind === 'add' && draft}
		<AddHoldingForm
			accountId={account.id}
			{draft}
			bind:busy
			onsaved={finishAdd}
			oncancel={closeForm}
		/>
	{/if}

	{#if hidesEmpty}
		<div class="ui-table-footer">
			<Button data-toggle-empty disabled={busy} onclick={() => (showEmpty = !showEmpty)}>
				{showEmpty ? 'Hide empty holdings' : `Show ${count(empty.length)}`}
			</Button>
		</div>
	{/if}

	{#if chosen !== null && loaded.history}
		<History
			{account}
			asset={chosen}
			history={loaded.history}
			bind:busy
			{isStale}
			onchoose={(asset) => {
				clearStatus();
				return choose(asset);
			}}
			onolder={showOlder}
			onconfirm={clearStatus}
			ondeleted={finishDelete}
		>
			{#snippet notice()}{@render result('history')}{/snippet}
		</History>
	{/if}
</div>
