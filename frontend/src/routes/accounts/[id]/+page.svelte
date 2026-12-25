<script lang="ts">
	import { tick } from 'svelte';
	import { page } from '$app/state';
	import { reload } from '$lib/moves';
	import { PageHeader } from '$lib/ui';
	import AccountDetails from '../AccountDetails.svelte';
	import AccountNotFound from '../AccountNotFound.svelte';
	import CurrencySetup from '../CurrencySetup.svelte';
	import { parseId } from '../data';
	import LoadProblem from '../LoadProblem.svelte';
	import type { AccountPage } from '../pages';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();

	let shown = $derived(data);
	const askedId = $derived(parseId(page.url.searchParams.get('holding')));

	/** A refresh after a save found that the account can't be shown any more. */
	async function replace(next: AccountPage) {
		shown = next;
		await tick();
		document.querySelector('h1')?.focus();
	}
</script>

{#if shown.state === 'not-found'}
	<AccountNotFound />
{:else if shown.state === 'needs-currency'}
	<CurrencySetup onsaved={reload} />
{:else if shown.state === 'failed'}
	<PageHeader title="Account" />
	<LoadProblem reason={shown.reason} onretry={reload} />
{:else}
	{#key shown}
		<AccountDetails initial={shown} {askedId} onreplaced={replace} />
	{/key}
{/if}
