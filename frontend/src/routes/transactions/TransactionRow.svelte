<script lang="ts">
	import { tick } from 'svelte';
	import { api, unwrap, type Schemas } from '$lib/api/client';
	import { formatDate } from '$lib/format';
	import { Button, Notice, SavingNote, SelectField, type SelectGroup } from '$lib/ui';
	import {
		categoryToChoose,
		countParts,
		describeAccounts,
		describeChange,
		DIRECTIONS,
		loadEntry,
		nameOf,
		readFailure,
		titleOf,
		type Names,
		type Transaction
	} from './data';
	import NewCategoryForm from './NewCategoryForm.svelte';
	import Reason from './Reason.svelte';
	import TransactionDetails from './TransactionDetails.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		/** The choices for a category. */
		groups: SelectGroup[];
		/** Nothing can be saved, because the page shows the books from before a save. */
		disabled: boolean;
		/** How many rows are saving, this one included. */
		rowsSaving: number;
		/** Load the page again. The text says what was saved, in case that fails. */
		onsaved: (saved: string, isNewCategory?: boolean) => Promise<void>;
		ondeleted: (saved: string) => Promise<void>;
	}

	let {
		transaction,
		names,
		groups,
		disabled,
		rowsSaving = $bindable(),
		onsaved,
		ondeleted
	}: Props = $props();

	const NEW = 'new';

	const id = $derived(transaction.id);
	const title = $derived(titleOf(transaction));
	const category = $derived(categoryToChoose(transaction));
	const options = $derived.by(() => {
		// Such as the other side of an opening balance.
		const isElsewhere = category !== null && !names.categories.includes(category);
		return [
			...(isElsewhere ? [{ value: category, label: nameOf(category, names) }] : []),
			...groups,
			{ value: NEW, label: 'Something new…' }
		];
	});

	/** What was chosen and isn't in the books yet. */
	let chosen = $state<string | null>(null);
	let isNaming = $state(false);
	let isOpen = $state(false);
	let saving = $state(false);
	let error = $state<string | null>(null);
	let row: HTMLTableRowElement | undefined = $state();

	/** Count a save, so that nothing starts that would get in its way. */
	async function track(save: () => Promise<void>): Promise<void> {
		rowsSaving += 1;
		try {
			await save();
		} finally {
			rowsSaving -= 1;
		}
	}

	/** Whether it worked. If it didn't, the row says why. */
	async function change(
		body: Omit<Schemas['TransactionUpdateIn'], 'expected'>,
		saved: string
	): Promise<boolean> {
		error = null;
		saving = true;
		let isSaved = false;
		await track(async () => {
			try {
				const { text } = await loadEntry(id);
				await unwrap(
					api.PATCH('/api/transactions/{entry_id}', {
						params: { path: { entry_id: id } },
						body: { expected: text, ...body }
					})
				);
				isSaved = true;
			} catch (err) {
				const { reason, isStale } = readFailure(err);
				if (isStale) {
					await onsaved('Nothing was saved.');
				}
				error = reason;
				return;
			}
			await onsaved(saved, body.new_category != null);
		});
		saving = false;
		return isSaved;
	}

	async function choose(value: string) {
		isNaming = value === NEW;
		if (isNaming) {
			return;
		}
		chosen = value;
		if (saving) {
			// The save that's running goes on with this one.
			return;
		}
		let wanted: string | null = null;
		while (chosen !== null && chosen !== wanted) {
			wanted = chosen;
			const isSaved = await change(
				{ category: wanted, review: 'reviewed' },
				`${title} is in ${nameOf(wanted, names)} now.`
			);
			if (!isSaved) {
				break;
			}
		}
		// From here on the picker shows what's in the books.
		chosen = null;
	}

	async function addCategory(name: string): Promise<void> {
		const saved = `${title} is in ${nameOf(name, names)} now.`;
		if (await change({ new_category: name, review: 'reviewed' }, saved)) {
			await stopNaming();
		}
	}

	async function stopNaming() {
		isNaming = false;
		error = null;
		await focusOn('select');
	}

	async function markReviewed() {
		if (!saving) {
			await change({ review: 'reviewed' }, `${title} is marked as reviewed.`);
		}
	}

	async function close() {
		isOpen = false;
		await focusOn('[data-details]');
	}

	async function focusOn(selector: string) {
		await tick();
		row?.querySelector<HTMLElement>(selector)?.focus();
	}

	const uid = $props.id();
	const amounts = $derived(describeChange(transaction));
	/** What a new category starts as. It's likely like the one it replaces: a refund stays one. */
	const direction = $derived.by(() => {
		const root = category?.split(':')[0];
		return (
			DIRECTIONS.find(({ value }) => value === root)?.value ??
			(transaction.kind === 'income' ? 'Income' : 'Expenses')
		);
	});
</script>

<tr data-transaction={id} bind:this={row}>
	<td class="ui-table__date" data-fold="detail">{formatDate(transaction.date)}</td>
	<td data-fold="main">
		<span id="{uid}-payee">{transaction.payee || 'No payee'}</span>
		{#if transaction.review === 'to_review'}
			<span class="ui-table__tag ui-table__warning">To review</span>
		{/if}
		{#if transaction.upcoming}
			<span class="ui-table__tag">Upcoming</span>
		{/if}
		{#if transaction.note}
			<span class="ui-table__comment">{transaction.note}</span>
		{/if}
		<SavingNote {saving} />
	</td>
	<td class="ui-table__category" data-fold="category">
		{#if category !== null && id}
			<SelectField
				label="Category for {title}"
				labelHidden
				{options}
				{disabled}
				bind:value={() => (isNaming ? NEW : (chosen ?? category)), (value) => void choose(value)}
			/>
		{:else if transaction.categories.length > 1}
			Split, {countParts(transaction)} parts
		{:else if transaction.kind !== 'move' && transaction.kind !== 'trade'}
			{transaction.categories.map((name) => nameOf(name, names)).join('')}
		{/if}
	</td>
	<td class="ui-table__account" data-fold="account">{describeAccounts(transaction, names)}</td>
	<td class="ui-table__number" data-fold="figure">
		{#each amounts as amount, index (index)}
			<div>{amount}</div>
		{/each}
	</td>
	<td
		class="ui-table__action"
		data-fold="action"
		data-wide={transaction.review === 'to_review' ? 'true' : undefined}
	>
		{#if id}
			<div class="ui-table__buttons">
				{#if transaction.review === 'to_review'}
					<Button aria-describedby="{uid}-payee" {disabled} onclick={markReviewed}
						>Mark as reviewed</Button
					>
				{/if}
				<Button
					aria-label="Details of {title}"
					aria-expanded={isOpen}
					data-details
					onclick={() => (isOpen = !isOpen)}>Details</Button
				>
			</div>
		{/if}
	</td>
</tr>
{#if error}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<Notice tone="error"><Reason text={error} /></Notice>
		</td>
	</tr>
{/if}
{#if isNaming}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<NewCategoryForm
				{title}
				{direction}
				{saving}
				{disabled}
				onsave={addCategory}
				oncancel={stopNaming}
			/>
		</td>
	</tr>
{/if}
{#if isOpen}
	<tr class="ui-table__more" data-transaction={id}>
		<td colspan="6" data-fold="all">
			<TransactionDetails
				{transaction}
				{names}
				{disabled}
				{track}
				{onsaved}
				{ondeleted}
				onclose={close}
			/>
		</td>
	</tr>
{/if}
