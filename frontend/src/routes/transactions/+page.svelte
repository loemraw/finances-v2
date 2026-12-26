<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { Notice, PageHeader } from '$lib/ui';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

<PageHeader title="Transactions" />

<BooksProblem problem={data.problem} />
<Notice>Transactions is not built yet.</Notice>
