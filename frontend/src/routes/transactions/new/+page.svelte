<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { reload } from '$lib/moves';
	import { LoadProblem, Notice, PageHeader } from '$lib/ui';
	import AddForm from './AddForm.svelte';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

<PageHeader title="Add transaction" />

<BooksProblem problem={data.problem} />

{#if data.state === 'failed'}
	{#if data.reason !== data.problem}
		<LoadProblem reason={data.reason} onretry={reload} />
	{/if}
{:else if data.active.length === 0}
	<Notice>To add a transaction, first <a href="/accounts/new">add an account</a>.</Notice>
{:else if data.book.main === null}
	<Notice>
		To add a transaction, first choose your main asset on the <a href="/accounts">Accounts</a> page.
	</Notice>
{:else}
	<AddForm main={data.book.main} names={data.names} active={data.active} />
{/if}
