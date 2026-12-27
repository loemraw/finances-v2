<script lang="ts">
	import { tick } from 'svelte';
	import { page } from '$app/state';
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { LoadProblem, PageHeader } from '$lib/ui';
	import AccountDetails from '../AccountDetails.svelte';
	import AccountNotFound from '../AccountNotFound.svelte';
	import type { AccountPage } from '../pages';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown: AccountPage = $derived(data);
	const asked = $derived(page.url.searchParams.get('holding'));

	/** A refresh after a save found that the account can't be shown any more. */
	async function replace(next: AccountPage) {
		shown = next;
		await tick();
		document.querySelector('h1')?.focus();
	}
</script>

{#if shown.state === 'not-found'}
	<AccountNotFound />
{:else if shown.state === 'failed'}
	<PageHeader title="Account" />
	<BooksProblem problem={shown.problem} />
	{#if shown.reason !== shown.problem}
		<LoadProblem reason={shown.reason} onretry={reload} />
	{/if}
{:else}
	{#key shown}
		<AccountDetails initial={shown} {asked} onreplaced={replace} />
	{/key}
{/if}
