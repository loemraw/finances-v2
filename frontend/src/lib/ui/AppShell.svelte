<script lang="ts" module>
	export interface NavItem {
		label: string;
		href: string;
	}
</script>

<script lang="ts">
	import { untrack, type Snippet } from 'svelte';
	import ThemeToggle from './ThemeToggle.svelte';

	interface Props {
		currentPath: string;
		navItems?: NavItem[];
		brandLabel?: string;
		brandHref?: string;
		settingsLabel?: string;
		settingsHref?: string;
		class?: string;
		children: Snippet;
	}

	const DEFAULT_NAV_ITEMS: NavItem[] = [
		{ label: 'Accounts', href: '/accounts' },
		{ label: 'Transactions', href: '/transactions' },
		{ label: 'Budgets', href: '/budgets' }
	];

	let {
		currentPath,
		navItems = DEFAULT_NAV_ITEMS,
		brandLabel = 'finances-v2',
		brandHref = '/',
		settingsLabel = 'Settings',
		settingsHref = '/settings',
		class: className,
		children
	}: Props = $props();

	let menuOpen = $state(false);
	let menuButtonEl: HTMLButtonElement | undefined = $state();
	let lastPath = untrack(() => currentPath);

	const classes = $derived(className ? `ui-app-shell ${className}` : 'ui-app-shell');

	function isRouteActive(path: string, href: string): boolean {
		if (href === '/') {
			return path === '/';
		}
		return path === href || path.startsWith(`${href}/`);
	}

	function toggleMenu(): void {
		menuOpen = !menuOpen;
	}

	function closeMenu(): void {
		menuOpen = false;
	}

	function handleKeydown(event: KeyboardEvent): void {
		if (event.key === 'Escape' && menuOpen) {
			event.preventDefault();
			menuOpen = false;
			menuButtonEl?.focus();
		}
	}

	$effect(() => {
		if (currentPath !== lastPath) {
			lastPath = currentPath;
			menuOpen = false;
		}
	});

	$effect(() => {
		if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
			return;
		}
		const mediaQuery = window.matchMedia('(min-width: 768px)');
		const handleViewportChange = (event: MediaQueryListEvent) => {
			if (event.matches) {
				menuOpen = false;
			}
		};
		if (mediaQuery.matches) {
			menuOpen = false;
		}
		mediaQuery.addEventListener('change', handleViewportChange);
		return () => {
			mediaQuery.removeEventListener('change', handleViewportChange);
		};
	});

	const settingsActive = $derived(isRouteActive(currentPath, settingsHref));
</script>

<svelte:window onkeydown={handleKeydown} />

<div class={classes} data-ui="app-shell">
	<a href="#main-content" class="ui-skip-link" data-ui="skip-link">
		<span class="ui-skip-link__inner">Skip to main content</span>
	</a>

	<header class="ui-topbar" data-ui="topbar">
		<div class="ui-topbar__inner" data-ui="topbar-inner">
			<div class="ui-topbar__left" data-ui="topbar-left">
				<a href={brandHref} class="ui-topbar__brand" data-ui="brand-link" onclick={closeMenu}>
					{brandLabel}
				</a>

				<nav aria-label="Primary" class="ui-topbar__nav" data-ui="primary-nav">
					{#each navItems as item (item.href)}
						{@const active = isRouteActive(currentPath, item.href)}
						<a
							href={item.href}
							class="ui-topbar__link"
							data-ui="nav-link"
							aria-current={active ? 'page' : undefined}
							data-active={active ? 'true' : undefined}
						>
							{item.label}
						</a>
					{/each}
				</nav>
			</div>

			<div class="ui-topbar__utils" data-ui="utility-nav">
				<ThemeToggle />
				<a
					href={settingsHref}
					class="ui-topbar__link"
					data-ui="nav-link"
					aria-current={settingsActive ? 'page' : undefined}
					data-active={settingsActive ? 'true' : undefined}
				>
					{settingsLabel}
				</a>
			</div>

			<button
				bind:this={menuButtonEl}
				type="button"
				class="ui-topbar__menu-button"
				data-ui="menu-toggle"
				data-state={menuOpen ? 'open' : 'closed'}
				aria-expanded={menuOpen}
				aria-controls="mobile-nav-panel"
				onclick={toggleMenu}
			>
				Menu
			</button>
		</div>

		{#if menuOpen}
			<div
				id="mobile-nav-panel"
				class="ui-topbar__mobile-panel"
				data-ui="mobile-menu"
				data-state="open"
			>
				<nav aria-label="Mobile" class="ui-topbar__mobile-nav" data-ui="mobile-nav">
					{#each navItems as item (item.href)}
						{@const active = isRouteActive(currentPath, item.href)}
						<a
							href={item.href}
							class="ui-topbar__mobile-link"
							data-ui="mobile-nav-link"
							aria-current={active ? 'page' : undefined}
							data-active={active ? 'true' : undefined}
							onclick={closeMenu}
						>
							{item.label}
						</a>
					{/each}
					<a
						href={settingsHref}
						class="ui-topbar__mobile-link"
						data-ui="mobile-nav-link"
						aria-current={settingsActive ? 'page' : undefined}
						data-active={settingsActive ? 'true' : undefined}
						onclick={closeMenu}
					>
						{settingsLabel}
					</a>
				</nav>
				<div class="ui-topbar__mobile-utils" data-ui="mobile-utility-nav">
					<ThemeToggle class="ui-topbar__mobile-theme-toggle" />
				</div>
			</div>
		{/if}
	</header>

	<main id="main-content" tabindex="-1" class="ui-main" data-ui="main">
		<div class="ui-container" data-ui="container">
			{@render children()}
		</div>
	</main>
</div>
