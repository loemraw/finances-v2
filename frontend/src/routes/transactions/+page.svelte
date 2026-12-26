<script lang="ts">
	import { goto } from '$app/navigation';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { searchAddress } from '$lib/navigation';
	import { Button, LinkButton, LoadProblem, Notice, PageHeader, TextField } from '$lib/ui';
	import { HELP_ADDRESS } from './data';
	import TransactionList from './TransactionList.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	/** What is typed, which starts as what the address asks for. */
	let typed = $derived(data.q);
	let search: HTMLFormElement | undefined = $state();

	async function find(q: string) {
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
</script>

<PageHeader title="Transactions">
	{#snippet actions()}
		<LinkButton href="/transactions/new">Add transaction</LinkButton>
	{/snippet}
</PageHeader>

<BooksProblem problem={data.problem} />

<form class="ui-search" role="search" onsubmit={submit} bind:this={search}>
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

{#if data.state === 'ready'}
	{#key data}
		<TransactionList initial={data} />
	{/key}
{:else if data.state === 'refused'}
	<Notice tone="error"><pre class="ui-code">{data.reason}</pre></Notice>
{:else if data.reason !== data.problem}
	<LoadProblem reason={data.reason} onretry={reload} />
{/if}
