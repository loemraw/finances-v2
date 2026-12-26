<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { loadProblem } from '$lib/books/book';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { searchAddress } from '$lib/navigation';
	import { Button, LinkButton, LoadProblem, Notice, PageHeader, TextField } from '$lib/ui';
	import { HELP_ADDRESS, lastAccountNames, loadAccountNames } from './data';
	import Reason from './Reason.svelte';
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
		sent = q === data.q ? null : q;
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

	const asked = $derived(data.q);
	$effect(() => {
		// Going back or following a link always changes the field.
		if (asked !== sent || !isTyping) {
			typed = asked;
		}
		sent = null;
	});

	onMount(() => {
		void loadRest();
		const timer = setTimeout(() => (isNamed = true), PATIENCE);
		return () => clearTimeout(timer);
	});
</script>

<PageHeader title="Transactions">
	{#snippet actions()}
		<LinkButton href="/transactions/new">Add transaction</LinkButton>
	{/snippet}
</PageHeader>

<BooksProblem {problem} oncheck={checkAgain} />

<form
	class="ui-search"
	role="search"
	onsubmit={submit}
	oninput={() => (isTyping = true)}
	bind:this={search}
>
	<TextField
		label="Search transactions"
		type="search"
		class="ui-search__field"
		bind:value={typed}
	/>
	{#if data.q}
		<Button onclick={clear}>Clear search</Button>
	{/if}
	<a class="ui-inline-link" href={HELP_ADDRESS} target="_blank" rel="noreferrer">Search help</a>
</form>

<UnsavedNotice />

{#if data.state === 'ready'}
	{#if isNamed}
		{#key data}
			<TransactionList initial={data} {accounts} />
		{/key}
	{/if}
{:else if data.state === 'refused'}
	<Notice tone="error"><Reason text={data.reason} /></Notice>
{:else if data.reason !== problem}
	<LoadProblem reason={data.reason} onretry={checkAgain} />
{/if}
