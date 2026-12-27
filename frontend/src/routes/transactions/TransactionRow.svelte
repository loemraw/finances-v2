<script lang="ts">
	import { onDestroy, tick, untrack } from 'svelte';
	import { on } from 'svelte/events';
	import { api, unwrap, type Schemas } from '$lib/api/client';
	import { formatDate, formatMoney } from '$lib/format';
	import { Button, focusLost, Notice, SavingNote, SelectField, type SelectGroup } from '$lib/ui';
	import {
		categoryPostings,
		describeAccounts,
		describeChange,
		describePart,
		exactChange,
		DIRECTIONS,
		nameOf,
		outcomeOf,
		readFailure,
		titleOf,
		type Names,
		type Transaction
	} from './data';
	import { keptText } from './kept.svelte';
	import NewCategoryForm from './NewCategoryForm.svelte';
	import SaveFailure from './SaveFailure.svelte';
	import type { Outcome } from './shown';
	import TransactionDetails from './TransactionDetails.svelte';
	import { tellFailure, type Told } from './unsaved.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		/** The choices for a category. */
		groups: SelectGroup[];
		/** What the part that counts for a figure is in, if the list was opened from one. */
		main?: string | null;
		/** Nothing can be saved, because the page shows the books from before a save. */
		disabled: boolean;
		/** How many rows are saving, this one included. */
		rowsSaving: number;
		/** Register an open editor until its row closes or disappears. */
		editing: () => () => void;
		/** Load the page again, and say what was saved. */
		onsaved: (outcome: Outcome) => Promise<void>;
	}

	let {
		transaction,
		names,
		groups,
		main = null,
		disabled,
		rowsSaving = $bindable(),
		editing,
		onsaved
	}: Props = $props();

	const NEW = 'new';
	const CHANGED = {
		what: "This changed since you opened it, so your change wasn't saved.",
		reason: 'Check it and try again.'
	};

	const id = $derived(transaction.id);
	const title = $derived(titleOf(transaction));
	const payee = $derived(transaction.payee || 'No payee');
	const isToReview = $derived(transaction.review === 'to_review');
	const parts = $derived(categoryPostings(transaction));
	const isSplit = $derived(parts.length > 1);
	/** Only a single posting offers a picker. Moves and trades have none. */
	const category = $derived(parts.length === 1 ? (parts[0]?.account ?? null) : null);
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
	/** Why the last save failed, and the text that the transaction had then. */
	let failed = $state.raw<{ told: Told; text: string } | null>(null);
	/** Why saving or deleting in the details failed. */
	let problem = $state<string | null>(null);
	/** Another text means that saving it has worked since. */
	const error = $derived(failed?.text === transaction.text ? failed.told : null);
	let row: HTMLTableSectionElement | undefined = $state();
	/** The save that's running. It gives the new text of the transaction, or null if it failed. */
	let running: Promise<string | null> | null = null;
	/** A category is being saved, or waits for another save of this row. */
	let isChoosing = false;
	let isGone = false;

	/** Count a save, so that nothing starts that would get in its way. */
	async function track<T>(save: () => Promise<T>): Promise<T> {
		rowsSaving += 1;
		try {
			return await save();
		} finally {
			rowsSaving -= 1;
		}
	}

	/**
	 * Save a change to the text that someone saw when they made it. Returns the new text. If it
	 * failed that's null, and the row says why, or the page does if the row is gone.
	 */
	async function change(
		body: Omit<Schemas['TransactionUpdateIn'], 'expected'>,
		expected: string,
		saved: string,
		describeAttempt: () => string
	): Promise<string | null> {
		failed = null;
		saving = true;
		running = track(async () => {
			let text: string;
			try {
				({ text } = await unwrap(
					api.PATCH('/api/transactions/{entry_id}', {
						params: { path: { entry_id: id } },
						body: { expected, ...body }
					})
				));
			} catch (err) {
				const failure = readFailure(err);
				if (failure.isStale || failure.isUnclear) {
					await onsaved({ ...outcomeOf(failure), isNewCategory: body.new_category != null });
				}
				const attempt = { title, done: describeAttempt() };
				tellFailure(isGone, attempt, failure, (told) => {
					failed = { told: failure.isStale ? CHANGED : told, text: transaction.text };
				});
				return null;
			}
			problem = null;
			await onsaved({ text: saved, isSaved: true, isNewCategory: body.new_category != null });
			return text;
		});
		const text = await running;
		running = null;
		saving = false;
		return text;
	}

	async function choose(value: string) {
		isNaming = value === NEW;
		if (isNaming) {
			return;
		}
		chosen = value;
		if (isChoosing) {
			// The one that's being saved goes on with this one.
			return;
		}
		isChoosing = true;
		// What this row saves itself in the meantime is no surprise to anyone.
		const seen = transaction.text;
		let expected = (await running) ?? seen;
		let wanted: string | null = null;
		while (chosen !== null && chosen !== wanted) {
			wanted = chosen;
			const text = await change(
				{ category: wanted, review: 'reviewed' },
				expected,
				`${payee} is now in ${nameOf(wanted, names)}`,
				// What was chosen last, which may be after this save started.
				() => `changed to "${nameOf(chosen ?? value, names)}"`
			);
			if (text === null) {
				break;
			}
			expected = text;
		}
		// From here on the picker shows what's in the books.
		chosen = null;
		isChoosing = false;
	}

	async function addCategory(name: string): Promise<void> {
		const text = await change(
			{ new_category: name, review: 'reviewed' },
			transaction.text,
			`${payee} is now in ${nameOf(name, names)}`,
			() => `changed to "${nameOf(name, names)}"`
		);
		if (text !== null) {
			await stopNaming();
		}
	}

	async function stopNaming() {
		isNaming = false;
		failed = null;
		await focusOn('select');
	}

	async function markReviewed() {
		if (!saving) {
			const attempt = () => 'marked as reviewed';
			await change({ review: 'reviewed' }, transaction.text, `${payee} is reviewed`, attempt);
			// A button that can't be pressed loses the focus.
			await focusLost(() => row?.querySelector<HTMLElement>('[data-mark]'));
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

	$effect(() => {
		if (isOpen || isNaming) return untrack(editing);
	});

	onDestroy(() => {
		isGone = true;
	});

	/** The Details button is also the keyboard action for all the lines in the group. */
	function openFromLine(group: HTMLTableSectionElement) {
		if (!id) return;
		return on(group, 'click', ({ target }) => {
			if (
				target instanceof Element &&
				target.closest('[data-line]') &&
				!target.closest('button, select') &&
				!window.getSelection()?.toString()
			) {
				group.querySelector<HTMLButtonElement>('[data-details]')?.click();
			}
		});
	}

	const uid = $props.id();
	const lines = $derived(isSplit ? parts : [null]);
	const date = $derived(formatDate(transaction.date));
	const account = $derived(describeAccounts(transaction, names));
	const amounts = $derived(describeChange(transaction));
	const total = $derived(isSplit ? transaction.change.map(exactChange) : amounts);
	/** What counts for the figure that the list was opened from, if that isn't all of it. */
	const part = $derived.by(() => {
		const counted = transaction.counted == null ? null : formatMoney(transaction.counted, main);
		return amounts.length === 1 && amounts[0] === counted ? null : counted;
	});
	/** What a new category starts as. It's likely like the one it replaces: a refund stays one. */
	const direction = $derived.by(() => {
		const root = category?.split(':')[0];
		return (
			DIRECTIONS.find(({ value }) => value === root)?.value ??
			(transaction.kind === 'income' ? 'Income' : 'Expenses')
		);
	});
</script>

{#snippet accountChange()}
	{#each total as amount, index (index)}
		{@const incoming = isSplit
			? !transaction.change[index]?.quantity.startsWith('-')
			: transaction.kind === 'income'}
		<div data-positive={incoming || undefined}>{amount}</div>
	{/each}
{/snippet}

{#snippet counted()}
	<span class="ui-table__note">counts as <span class="ui-amount">{part}</span> here</span>
{/snippet}

<tbody
	data-transaction={id}
	data-review={isToReview || undefined}
	data-split={isSplit || undefined}
	data-open={isOpen || undefined}
	bind:this={row}
	{@attach openFromLine}
>
	{#each lines as posting, index (index)}
		<tr data-line data-last={index === lines.length - 1 || undefined}>
			<td class="ui-register__date">{date}</td>
			<td class="ui-register__payee">
				<div class="ui-register__who">
					<div>
						<strong id={index === 0 ? `${uid}-payee` : undefined}>{payee}</strong>
						{#if index === 0}
							{#if posting}
								<span class="ui-announced" id="{uid}-split">Split, {parts.length} parts</span>
							{/if}
							{#if isToReview && !saving}
								<span class="ui-announced">To review</span>
							{/if}
							<SavingNote {saving} class="ui-register__tag" />
							{#if !isOpen && keptText(id)}
								<span class="ui-register__tag">Not saved</span>
							{/if}
							{#if transaction.upcoming}
								<span class="ui-register__tag">Upcoming</span>
							{/if}
							{#if transaction.note}
								<span class="ui-register__note">{transaction.note}</span>
							{/if}
						{/if}
					</div>
					{#if id && isToReview && index === 0}
						<Button
							aria-describedby="{uid}-payee"
							aria-label="Mark as reviewed"
							data-mark
							disabled={disabled || saving}
							onclick={markReviewed}>Mark reviewed</Button
						>
					{/if}
				</div>
			</td>
			<td class="ui-register__account">{account}</td>
			<td class="ui-register__category">
				{#if posting}
					<span aria-hidden="true" class="ui-register__branch"></span>
					{nameOf(posting.account, names)}
				{:else if category !== null && id}
					<SelectField
						label="Category for {title}"
						labelHidden
						{options}
						{disabled}
						value={isNaming ? NEW : (chosen ?? category)}
						onchoose={(value) => void choose(value)}
					/>
				{:else if category !== null}
					{nameOf(category, names)}
				{/if}
			</td>
			<td class="ui-table__number">
				{#if posting}
					<div data-positive={posting.amount.quantity.startsWith('-') || undefined}>
						{describePart(posting.amount)}
					</div>
				{:else}
					{@render accountChange()}
					{#if part !== null}
						{@render counted()}
					{/if}
				{/if}
			</td>
			{#if index === 0}
				<td class="ui-register__action" rowspan={lines.length}>
					{#if id}
						<Button
							aria-label="Details of {title}"
							aria-describedby={isSplit ? `${uid}-split` : undefined}
							aria-expanded={isOpen}
							data-details
							onclick={() => (isOpen = !isOpen)}><span>Details</span></Button
						>
					{/if}
				</td>
			{/if}
		</tr>
	{/each}
	{#if isSplit && ((isOpen && total.length) || part !== null)}
		<tr class="ui-register__summary" data-line>
			<td colspan="5">
				{#if isOpen && total.length}
					<div class="ui-register__total">
						Total <div>{@render accountChange()}</div>
					</div>
				{/if}
				{#if part !== null}
					{@render counted()}
				{/if}
			</td>
			<td></td>
		</tr>
	{/if}
	{#if error}
		<tr class="ui-table__more">
			<td colspan="6" data-fold="all">
				<Notice tone="error"><SaveFailure {...error} /></Notice>
			</td>
		</tr>
	{/if}
	{#if isNaming}
		<tr class="ui-table__more">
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
		<tr class="ui-table__more">
			<td colspan="6" data-fold="all">
				<TransactionDetails
					{transaction}
					{names}
					{disabled}
					{track}
					{onsaved}
					bind:problem
					onclose={close}
				/>
			</td>
		</tr>
	{/if}
</tbody>
