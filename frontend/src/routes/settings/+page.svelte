<script lang="ts">
	import BooksProblem from '$lib/books/BooksProblem.svelte';
	import { Notice, PageHeader } from '$lib/ui';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
</script>

<PageHeader title="Settings" />

<BooksProblem problem={data.problem} />
<Notice>Settings is not built yet.</Notice>
