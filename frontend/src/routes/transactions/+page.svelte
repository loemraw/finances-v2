<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { navigating } from '$app/state';
	import { loadProblem } from '$lib/books/book';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { addAddress, searchAddress } from '$lib/navigation';
	import { Button, LinkButton, LoadProblem, Notice, PageHeader, Reason, TextField } from '$lib/ui';
	import { HELP_ADDRESS, lastAccountNames, loadAccountNames, TO_REVIEW } from './data';
	import { takeCancelled } from './shown';
	import TransactionList from './TransactionList.svelte';
	import UnsavedNotice from './UnsavedNotice.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	/** How long the rows wait for the names of the accounts, which take longer with many years. */
	const PATIENCE = 500;

	/** What is typed, which starts as what the address asks for. */
	let typed = $state(untrack(() => data.q));
	/** The search that was sent from the field, until it's answered. */
	let sent: string | null = null;
	/** Something was typed since then, so its answer leaves the field alone. */
	let isTyping = false;
	/** What's wrong with the books, which the rows don't wait for. */
	let problem = $state(untrack(() => (data.state === 'failed' ? data.problem : null)));
	let accounts = $state.raw(lastAccountNames());
	let isNamed = $state(false);
	let transactions: TransactionList | undefined = $state();
	const controls = $derived(transactions?.controls());
	let header: HTMLElement | undefined = $state();
	let search: HTMLFormElement | undefined = $state();

	async function loadRest() {
		await Promise.all([
			loadProblem().then((found) => (problem = found)),
			loadAccountNames().then((names) => {
				accounts = names;
				isNamed = true;
			})
		]);
	}

	async function checkAgain() {
		await Promise.all([reload(), loadRest()]);
	}

	async function find(q: string) {
		sent = q;
		isTyping = false;
		// A newer search replaces one that is still loading.
		await goto(searchAddress(q), { keepFocus: true });
	}

	function submit(event: SubmitEvent) {
		event.preventDefault();
		void find(typed.trim());
	}

	function clear() {
		typed = '';
		search?.querySelector('input')?.focus();
		void find('');
	}

	/** Take up what the address asks for, once it's there. */
	function arrive(q: string) {
		if (!navigating.to) {
			// It only loaded again.
			return;
		}
		// Going back or following a link always changes the field.
		if (q !== sent || !isTyping) {
			typed = q;
		}
		if (takeCancelled()) {
			header?.querySelector('a')?.focus();
		} else if (q !== sent && (q || !isFirst)) {
			header?.querySelector('h1')?.focus({ preventScroll: true });
		}
		sent = null;
		isFirst = false;
	}

	let isFirst = true;
	$effect(() => {
		const { q } = data;
		untrack(() => arrive(q));
	});

	onMount(() => {
		void loadRest();
		const timer = setTimeout(() => (isNamed = true), PATIENCE);
		return () => clearTimeout(timer);
	});
</script>

<div bind:this={header}>
	<PageHeader title="Transactions" class="ui-register-header">
		{#snippet actions()}
			<LinkButton variant={controls?.editing ? 'secondary' : 'primary'} href={addAddress(data.q)}>
				<span aria-hidden="true">+</span> Add transaction
			</LinkButton>
		{/snippet}
	</PageHeader>
</div>

<BooksProblem {problem} oncheck={checkAgain} />

<div class="ui-register-tools">
	<nav aria-label="Transaction views">
		<a href={searchAddress('')} aria-current={data.q === '' ? 'page' : undefined}>All</a>
		<a
			href={searchAddress(TO_REVIEW)}
			aria-current={data.q === TO_REVIEW ? 'page' : undefined}
			aria-label={controls ? `${controls.toReview} to review` : undefined}
		>
			To review
			{#if controls}
				<span class="ui-register-tools__count">{controls.toReview}</span>
			{/if}
		</a>
	</nav>
	{#if controls && controls.found > 0}
		<Button class="ui-register-tools__mark" disabled={controls.disabled} onclick={controls.markAll}>
			Mark {controls.found > 1 ? 'all ' : ''}{controls.found} as reviewed
		</Button>
	{/if}
	<form
		class="ui-search"
		role="search"
		onsubmit={submit}
		oninput={() => (isTyping = true)}
		bind:this={search}
	>
		<TextField
			label="Search transactions"
			labelHidden
			placeholder="Search transactions"
			type="search"
			bind:value={typed}
		/>
		{#if data.q}
			<Button onclick={clear} aria-label="Clear search">
				<span>Clear search</span>
			</Button>
		{/if}
	</form>
	{#if !controls?.isNothingFound}
		<a class="ui-inline-link" href={HELP_ADDRESS} target="_blank" rel="noreferrer">Search help</a>
	{/if}
</div>

<UnsavedNotice />

{#if data.state === 'ready'}
	{#if isNamed}
		{#key data}
			<TransactionList initial={data} {accounts} bind:this={transactions} />
		{/key}
	{/if}
{:else if data.state === 'refused'}
	<Notice tone="error"><Reason reason={data.reason} /></Notice>
{:else if data.reason !== problem}
	<LoadProblem reason={data.reason} onretry={checkAgain} />
{/if}
