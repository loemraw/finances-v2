<script lang="ts">
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { api, reasonFor, unwrap } from '$lib/api/client';
	import {
		Button,
		CodeBlock,
		KeyValueList,
		LoadProblem,
		Notice,
		Reason,
		SavingNote
	} from '$lib/ui';
	import Composer from './composer/Composer.svelte';
	import { accountsIn } from './composer/lines';
	import {
		loadEntry,
		outcomeOf,
		readFailure,
		titleOf,
		withPlainLines,
		type Entry,
		type Names,
		type Transaction
	} from './data';
	import { keepText, keptText, settleText } from './kept.svelte';
	import KeptNotice from './KeptNotice.svelte';
	import type { Outcome } from './shown';
	import { tellFailure } from './unsaved.svelte';

	interface Props {
		transaction: Transaction;
		names: Names;
		disabled: boolean;
		/** Runs a save, and counts it. */
		track: <T>(save: () => Promise<T>) => Promise<T>;
		onsaved: (outcome: Outcome) => Promise<void>;
		/** Why the last save failed. */
		problem: string | null;
		onclose: () => Promise<void>;
	}

	let {
		transaction,
		names,
		disabled,
		track,
		onsaved,
		problem = $bindable(),
		onclose
	}: Props = $props();

	const before = untrack(() => keptText(transaction.id));
	/** What's in the books. A save only replaces this. */
	let entry = $state.raw<Entry | null>(before?.entry ?? null);
	let text = $state(before?.text ?? '');
	/** The categories that were chosen as new ones, to add with the text. */
	let added = $state.raw<string[]>(before?.added ?? []);
	/** The text is from before the row was closed. */
	let isRestored = $state(before !== undefined);
	let loadError = $state<string | null>(null);
	/** It has changed since it was opened, so what's in the books is shown next to what's typed. */
	let isBehind = $state(false);
	/** The text that the last save refused, so that it isn't said twice what's wrong with it. */
	let refused = $state<string | null>(null);
	let isConfirming = $state(false);
	let busy = $state<'saving' | 'deleting' | 'parting' | null>(null);
	let section: HTMLElement | undefined = $state();
	let composer: Composer | undefined = $state();
	let isGone = false;

	const title = $derived(titleOf(transaction));
	const facts = $derived([
		...(transaction.note ? [{ term: 'Note', value: transaction.note }] : []),
		...(entry
			? [{ term: 'Where it came from', value: `${entry.file}, line ${entry.line}`, mono: true }]
			: [])
	]);

	async function load() {
		try {
			const next = await loadEntry(transaction.id);
			// What has been typed stays, and so does what it was typed over.
			if (entry === null || text === entry.text || tidy(text) === next.text) {
				takeOver(next);
			}
			loadError = null;
		} catch (err) {
			loadError = entry === null ? readFailure(err).reason : null;
		}
	}

	/** Show what's in the books, for someone who hasn't typed anything. */
	function takeOver(next: Entry) {
		entry = next;
		text = next.text;
		added = [];
		isRestored = false;
		isBehind = false;
	}

	/** Without spaces at the ends of the lines, such as those after an account without an amount. */
	const tidy = (typed: string) => typed.replace(/[ \t]+$/gm, '');

	/** Go back to what's in the books. */
	function startOver() {
		if (entry) {
			takeOver(entry);
			problem = null;
			composer?.focus();
			void load();
		}
	}

	async function cancel() {
		keepText(transaction.id, null);
		await onclose();
	}

	/** Save or delete, going by the text that was shown. */
	async function run(
		doing: 'saving' | 'deleting',
		done: string,
		request: (expected: string) => Promise<void>
	) {
		if (busy || entry === null) {
			return;
		}
		busy = doing;
		problem = null;
		const { text: expected } = entry;
		await track(async () => {
			try {
				await request(expected);
			} catch (err) {
				await explain(err, done);
			}
		});
		busy = null;
	}

	async function explain(err: unknown, done: string) {
		const failure = readFailure(err);
		refused = text;
		tellFailure(isGone, { title, done }, failure, ({ what, reason }) => {
			problem = failure.isUnclear ? `${what} ${reason}` : reason;
		});
		if (failure.isStale) {
			try {
				const next = await loadEntry(transaction.id);
				if (text !== entry?.text) {
					entry = next;
					isBehind = true;
				} else {
					takeOver(next);
					if (busy === 'saving') {
						// Nothing was typed, so nothing is lost.
						problem = null;
					}
				}
			} catch (again) {
				problem = readFailure(again).reason;
			}
		}
		if (failure.isStale || failure.isUnclear) {
			// The row may be outdated too. Saving again doesn't have to wait for that.
			void onsaved(outcomeOf(failure));
		}
	}

	async function save() {
		if (disabled) {
			return;
		}
		const { id } = transaction;
		const typed = text;
		const used = accountsIn(typed);
		const newCategories = added.filter(
			(name) => used.includes(name) && !names.categories.includes(name)
		);
		await run('saving', 'saved', async (expected) => {
			const saved = await unwrap(
				api.PUT('/api/entries/{entry_id}', {
					params: { path: { entry_id: id } },
					body: {
						expected,
						text: tidy(typed),
						...(newCategories.length > 0 ? { new_categories: newCategories } : {})
					}
				})
			);
			const isDone = text === typed;
			settleText(id, typed, withPlainLines(saved));
			if (isDone) {
				takeOver(withPlainLines(saved));
			} else {
				// Someone went on typing, so the row stays open for that.
				entry = withPlainLines(saved);
				isBehind = false;
			}
			await onsaved({
				text: `${title} is saved`,
				isSaved: true,
				isNewCategory: newCategories.length > 0
			});
			if (isDone && !isGone) {
				await onclose();
			}
		});
	}

	async function remove() {
		const { id } = transaction;
		await run('deleting', 'deleted', async (expected) => {
			await unwrap(
				api.DELETE('/api/entries/{entry_id}', {
					params: { path: { entry_id: id } },
					body: { expected }
				})
			);
			keepText(id, null);
			await onsaved({ text: `Deleted ${title}`, isSaved: true, canUndo: true });
		});
	}

	/** What a sync took for a move goes back to what the banks sent. */
	async function takeApart() {
		if (busy) {
			return;
		}
		busy = 'parting';
		problem = null;
		await track(async () => {
			try {
				await unwrap(
					api.POST('/api/transactions/{entry_id}/apart', {
						params: { path: { entry_id: transaction.id } }
					})
				);
			} catch (err) {
				const failure = { ...readFailure(err), reason: reasonFor(err) };
				const attempt = { title, done: 'taken apart' };
				tellFailure(isGone, attempt, failure, ({ what, reason }) => {
					problem = failure.isUnclear ? `${what} ${reason}` : reason;
				});
				if (failure.isUnclear) {
					void onsaved(outcomeOf(failure));
				}
				return;
			}
			await onsaved({ text: `${title} is two transactions now`, isSaved: true });
			if (!isGone) {
				await onclose();
			}
		});
		busy = null;
	}

	async function ask(isAsking: boolean) {
		isConfirming = isAsking;
		if (!isAsking && !isBehind) {
			// It's kept, and the text is the one in the books, so nothing is wrong any more.
			problem = null;
		}
		await tick();
		section?.querySelector<HTMLElement>(isAsking ? '[data-confirm]' : '[data-delete]')?.focus();
	}

	onMount(() => {
		problem = null;
	});

	$effect(() => {
		if (entry) {
			keepText(transaction.id, text === entry.text ? null : { entry, text, added });
		}
	});

	onDestroy(() => {
		isGone = true;
	});

	// Each time the page loads again, because the text may be another one then.
	$effect(() => {
		void transaction;
		untrack(() => void load());
	});
</script>

<section class="ui-stack" aria-label="Details of {title}" tabindex="-1" bind:this={section}>
	<KeyValueList items={facts} />

	{#if loadError !== null}
		<LoadProblem reason={loadError} onretry={load} findLoaded={() => section} />
	{:else if entry !== null}
		{#if entry.recognized_move}
			<div class="ui-form__actions">
				<Button disabled={disabled || busy !== null || text !== entry.text} onclick={takeApart}
					>These are two transactions</Button
				>
				<SavingNote saving={busy === 'parting'} />
			</div>
		{/if}
		<form
			class="ui-stack"
			novalidate
			onsubmit={(event) => {
				event.preventDefault();
				void save();
			}}
		>
			{#if isRestored && text !== entry.text}
				<KeptNotice disabled={busy !== null} onstartover={startOver} />
			{/if}
			<div class={isBehind ? 'ui-compare' : undefined}>
				<Composer
					id={transaction.id}
					bind:text
					bind:added
					{names}
					quiet={problem !== null && text === refused}
					onsubmit={save}
					bind:this={composer}
				/>
				{#if isBehind}
					<div class="ui-field">
						<p class="ui-field__label">In the books now</p>
						<CodeBlock class="ui-compare__now" label="In the books now" text={entry.text} />
					</div>
				{/if}
			</div>
			{#if problem}
				<Notice tone="error">
					<Reason reason={problem} />
					{#if isBehind}<p>Saving again keeps what you typed.</p>{/if}
				</Notice>
			{/if}
			{#if isConfirming}
				<div
					class="ui-stack ui-stack--sm"
					role="group"
					aria-labelledby="confirm-{transaction.id}"
					tabindex="-1"
					data-confirm
				>
					<p id="confirm-{transaction.id}">
						Delete {title}? You can undo it on the History page.
					</p>
					<div class="ui-form__actions">
						<Button disabled={disabled || (busy !== null && busy !== 'deleting')} onclick={remove}
							>Delete</Button
						>
						<Button disabled={busy !== null} onclick={() => ask(false)}>Keep it</Button>
						<SavingNote saving={busy === 'deleting'} />
					</div>
				</div>
			{:else}
				<div class="ui-form__actions">
					<Button type="submit" variant="primary" {disabled}>Save</Button>
					<Button disabled={busy !== null} onclick={cancel}>Cancel</Button>
					<SavingNote saving={busy === 'saving'} />
					<Button
						class="ui-form__last"
						data-delete
						disabled={disabled || busy !== null}
						onclick={() => ask(true)}>Delete transaction</Button
					>
				</div>
			{/if}
		</form>
	{/if}
</section>
