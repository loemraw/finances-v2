<script lang="ts">
	import { onDestroy, onMount, tick, untrack } from 'svelte';
	import { api, ApiError, reasonFor, unwrap } from '$lib/api/client';
	import {
		Button,
		CodeBlock,
		focusLost,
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
		loadHalves,
		outcomeOf,
		readFailure,
		titleOf,
		withPlainLines,
		type Entry,
		type Names,
		type Transaction
	} from './data';
	import Halves from './Halves.svelte';
	import { keepText, keptText, settleText, tidy } from './kept.svelte';
	import KeptNotice from './KeptNotice.svelte';
	import type { Outcome } from './shown';
	import { tellFailure, tellGone } from './unsaved.svelte';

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

	/** How long "It's a move" waits for what could be the other half. */
	const PATIENCE = 1000;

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
	/** It isn't in the books any more, so there's nothing to save to. */
	let isMissing = $state(false);
	/** The text that the last save refused, so that it isn't said twice what's wrong with it. */
	let refused = $state<string | null>(null);
	/** The problem is only about saving that text. What's in the books now matters to any text. */
	let isAboutText = $state(false);
	/** A category that was typed and isn't in the books. */
	let missing = $state<string | null>(null);
	let isConfirming = $state(false);
	/** What could be the other half of a move, and the text that was there when it was asked for. */
	let halves = $state.raw<{ text: string; found: Transaction[] } | null>(null);
	let chosen = $state.raw<Transaction | null>(null);
	let busy = $state<'saving' | 'deleting' | 'parting' | 'joining' | null>(null);
	let section: HTMLElement | undefined = $state();
	let composer: Composer | undefined = $state();
	let isGone = false;

	const title = $derived(titleOf(transaction));
	/** What was wrong with another text says nothing about this one. */
	const told = $derived(isAboutText && text !== refused ? null : problem);
	const isOffering = $derived(halves?.text === text);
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
			const reason = isGoneFrom(err)
				? `${title} isn't in your books any more. ${UNDO_THAT}`
				: readFailure(err).reason;
			loadError = entry === null ? reason : null;
		}
	}

	/** Show what's in the books, for someone who hasn't typed anything. */
	function takeOver(next: Entry) {
		if (text === refused) {
			// Nobody has changed it, so the problem stays.
			refused = next.text;
		}
		entry = next;
		text = next.text;
		added = [];
		isRestored = false;
		isBehind = false;
		isMissing = false;
	}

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
		if (isMissing) {
			tellGone(transaction.id);
		} else {
			keepText(transaction.id, null);
		}
		await onclose();
		if (isMissing) {
			// Its row stayed until now, to say so.
			await onsaved({ text: 'Nothing was saved', isSaved: false });
		}
	}

	/** Save, delete or join, going by the text that was shown. */
	async function run(
		doing: 'saving' | 'deleting' | 'joining',
		done: string,
		request: (expected: string) => Promise<void>
	) {
		if (busy || entry === null) {
			return;
		}
		busy = doing;
		problem = null;
		isAboutText = false;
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

	const isGoneFrom = (err: unknown) => err instanceof ApiError && err.status === 404;

	const UNDO_THAT = 'If it was deleted by mistake, undo that on the History page.';

	function explainMissing() {
		const sentence = `${title} isn't in your books any more`;
		isAboutText = false;
		problem = `${sentence}${busy === 'saving' ? ", so this can't be saved" : ''}. ${UNDO_THAT}`;
		isMissing = true;
		isConfirming = false;
		halves = null;
		// The button that found out isn't there any more.
		void focusLost(() => section?.querySelector<HTMLElement>('[data-close]'));
	}

	async function explain(err: unknown, done: string) {
		if (isGoneFrom(err) && busy !== 'joining') {
			if (!isGone) {
				explainMissing();
				return;
			}
			if (busy === 'saving') {
				tellGone(transaction.id);
				return;
			}
		}
		// The other half may have changed or be gone, and only the app knows which one it was.
		const failure =
			busy === 'joining'
				? { ...readFailure(err, [404, 409]), reason: reasonFor(err) }
				: readFailure(err);
		refused = text;
		isAboutText = busy === 'saving' && !failure.isStale;
		tellFailure(isGone, { title, done }, failure, ({ what, reason }) => {
			problem = failure.isUnclear ? `${what} ${reason}` : reason;
		});
		if (failure.isStale) {
			halves = null;
			try {
				const next = await loadEntry(transaction.id);
				if (text !== entry?.text) {
					entry = next;
					isBehind = true;
				} else {
					takeOver(next);
					// If nothing was typed, a save has nothing to lose.
					problem = busy === 'saving' ? null : reasonFor(err);
				}
			} catch (again) {
				if (isGoneFrom(again)) {
					explainMissing();
					return;
				}
				problem = readFailure(again).reason;
			}
		}
		if (failure.isStale || failure.isUnclear) {
			// The row may be outdated too. Saving again doesn't have to wait for that.
			void onsaved(outcomeOf(failure));
		}
	}

	async function save() {
		if (disabled || isMissing) {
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

	/** Look for what could be the other half. Whether there's anything to choose from. */
	async function offerHalves(): Promise<boolean> {
		const asked = text;
		const isFound = loadHalves(transaction.id).then(
			(found) => {
				halves = found.length > 0 ? { text: asked, found } : null;
				chosen = null;
				return halves !== null;
			},
			// It can still be a move to another account.
			() => false
		);
		const tooLong = new Promise<false>((resolve) => setTimeout(() => resolve(false), PATIENCE));
		const isOffered = await Promise.race([isFound, tooLong]);
		if (isOffered) {
			await tick();
			section?.querySelector<HTMLElement>('[data-halves]')?.focus();
		}
		return isOffered;
	}

	async function join(other: Transaction) {
		const typed = text;
		await run('joining', `joined with ${titleOf(other)}`, async (expected) => {
			const joined = await unwrap(
				api.POST('/api/transactions/{entry_id}/join', {
					params: { path: { entry_id: transaction.id } },
					body: { expected, other: other.id, other_expected: other.text }
				})
			);
			const isDone = text === typed;
			await onsaved({
				text: `${title} and ${titleOf(other)} are one move now`,
				isSaved: true,
				canUndo: true,
				// The one it was started from may be gone.
				...(isDone ? { focus: joined.id } : {})
			});
			if (isDone && !isGone) {
				await onclose();
			}
		});
		if (!isGone) {
			await focusLost(() => section);
		}
	}

	function addMissing() {
		problem = null;
		composer?.addMissing();
	}

	function chooseAccount() {
		halves = null;
		composer?.chooseAccount();
	}

	async function keepBoth() {
		halves = null;
		problem = null;
		await tick();
		composer?.focusMove();
	}

	/** What a sync took for a move goes back to what the banks sent. */
	async function takeApart() {
		busy = 'parting';
		problem = null;
		isAboutText = false;
		await track(async () => {
			try {
				await unwrap(
					api.POST('/api/transactions/{entry_id}/apart', {
						params: { path: { entry_id: transaction.id } }
					})
				);
			} catch (err) {
				if (isGoneFrom(err) && !isGone) {
					explainMissing();
					return;
				}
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
			keepText(transaction.id, text === entry.text ? null : { title, entry, text, added });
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
					isOver={isMissing}
					quiet={isMissing || (problem !== null && text === refused)}
					bind:missing
					onmove={offerHalves}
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
			{#if halves && isOffering}
				<Halves
					{transaction}
					halves={halves.found}
					{names}
					disabled={disabled || (busy !== null && busy !== 'joining')}
					bind:chosen
					joining={busy === 'joining'}
					isTyped={text !== entry.text}
					onjoin={join}
					onother={chooseAccount}
					onclose={keepBoth}
				/>
			{/if}
			{#if told}
				<Notice tone="error">
					<div class="ui-stack ui-stack--sm">
						<Reason reason={told} />
						{#if isBehind}<p>Saving again keeps what you typed.</p>{/if}
						{#if missing && text === refused}
							<div><Button onclick={addMissing}>Add it as a new category</Button></div>
						{/if}
					</div>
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
			{:else if isMissing}
				<div><Button data-close onclick={cancel}>Close</Button></div>
			{:else if !(isOffering && chosen)}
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
