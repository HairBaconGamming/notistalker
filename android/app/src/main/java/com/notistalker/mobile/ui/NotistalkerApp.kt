package com.notistalker.mobile.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.SizeTransform
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Chat
import androidx.compose.material.icons.automirrored.outlined.Chat
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.outlined.Home
import androidx.compose.material.icons.outlined.Settings
import androidx.compose.material3.Badge
import androidx.compose.material3.BadgedBox
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Snackbar
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.notistalker.mobile.ui.screens.ChatScreen
import com.notistalker.mobile.ui.screens.ChatsScreen
import com.notistalker.mobile.ui.screens.HomeScreen
import com.notistalker.mobile.ui.screens.PairScreen
import com.notistalker.mobile.ui.screens.SettingsScreen
import com.notistalker.mobile.ui.theme.LocalNotistalkerColors

@Composable
fun NotistalkerApp(
    viewModel: MainViewModel,
    isDark: Boolean = false,
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val snackbarHostState = remember { SnackbarHostState() }
    val haptic = LocalHapticFeedback.current
    val extended = LocalNotistalkerColors.current
    val showBottomBar = state.screen in setOf(Screen.HOME, Screen.CHATS, Screen.SETTINGS)

    LaunchedEffect(state.message) {
        if (state.message.isNotBlank()) {
            snackbarHostState.showSnackbar(state.message)
            viewModel.clearMessage()
        }
    }

    BackHandler(enabled = state.screen == Screen.CHAT) {
        viewModel.backFromChat()
    }

    BackHandler(enabled = state.screen in setOf(Screen.CHATS, Screen.SETTINGS) && state.backTab != state.screen) {
        viewModel.backFromTab()
    }

    Scaffold(
        containerColor = MaterialTheme.colorScheme.background,
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        snackbarHost = {
            SnackbarHost(
                hostState = snackbarHostState,
                modifier = if (!showBottomBar) Modifier.navigationBarsPadding() else Modifier,
            ) { data ->
                Snackbar(
                    snackbarData = data,
                    shape = RoundedCornerShape(14.dp),
                    containerColor = MaterialTheme.colorScheme.onBackground,
                    contentColor = MaterialTheme.colorScheme.background,
                )
            }
        },
        bottomBar = {
            if (showBottomBar) {
                Surface(
                    color = MaterialTheme.colorScheme.surface,
                    tonalElevation = 0.dp,
                ) {
                    Column(modifier = Modifier.navigationBarsPadding()) {
                        HorizontalDivider(thickness = 0.8.dp, color = extended.cardBorder)
                        NavigationBar(
                            containerColor = Color.Transparent,
                            tonalElevation = 0.dp,
                            windowInsets = WindowInsets(0, 0, 0, 0),
                            modifier = Modifier.height(66.dp),
                        ) {
                            val itemColors = NavigationBarItemDefaults.colors(
                                selectedIconColor = MaterialTheme.colorScheme.primary,
                                selectedTextColor = MaterialTheme.colorScheme.primary,
                                indicatorColor = MaterialTheme.colorScheme.primaryContainer,
                                unselectedIconColor = MaterialTheme.colorScheme.onSurfaceVariant,
                                unselectedTextColor = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            NavigationBarItem(
                                selected = state.screen == Screen.HOME,
                                colors = itemColors,
                                onClick = {
                                    if (state.screen != Screen.HOME) {
                                        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                        viewModel.navigate(Screen.HOME)
                                    }
                                },
                                icon = {
                                    Icon(
                                        if (state.screen == Screen.HOME) Icons.Filled.Home else Icons.Outlined.Home,
                                        contentDescription = null,
                                    )
                                },
                                label = { Text("Tổng quan") },
                            )
                            NavigationBarItem(
                                selected = state.screen == Screen.CHATS,
                                colors = itemColors,
                                onClick = {
                                    if (state.screen != Screen.CHATS) {
                                        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                        viewModel.navigate(Screen.CHATS)
                                    }
                                },
                                icon = {
                                    val unread = state.bootstrap?.summary?.unread ?: 0
                                    val recalled = state.bootstrap?.summary?.recalled ?: 0
                                    BadgedBox(
                                        badge = {
                                            if (unread > 0) {
                                                Badge(
                                                    containerColor = extended.unreadAccent,
                                                    contentColor = Color.White,
                                                ) {
                                                    Text(if (unread > 99) "99+" else "$unread")
                                                }
                                            } else if (recalled > 0) {
                                                Badge(
                                                    containerColor = extended.recalledAccent,
                                                    contentColor = Color.White,
                                                )
                                            }
                                        },
                                    ) {
                                        Icon(
                                            if (state.screen == Screen.CHATS) Icons.AutoMirrored.Filled.Chat else Icons.AutoMirrored.Outlined.Chat,
                                            contentDescription = null,
                                        )
                                    }
                                },
                                label = { Text("Tin nhắn") },
                            )
                            NavigationBarItem(
                                selected = state.screen == Screen.SETTINGS,
                                colors = itemColors,
                                onClick = {
                                    if (state.screen != Screen.SETTINGS) {
                                        haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                        viewModel.navigate(Screen.SETTINGS)
                                    }
                                },
                                icon = {
                                    Icon(
                                        if (state.screen == Screen.SETTINGS) Icons.Filled.Settings else Icons.Outlined.Settings,
                                        contentDescription = null,
                                    )
                                },
                                label = { Text("Cài đặt") },
                            )
                        }
                    }
                }
            }
        },
    ) { padding ->
        Box(
            modifier = Modifier
                .fillMaxSize()
                .padding(bottom = padding.calculateBottomPadding()),
        ) {
            AnimatedContent(
                targetState = state.screen,
                transitionSpec = {
                    when {
                        targetState == Screen.CHAT -> {
                            (slideInHorizontally(tween(260)) { it / 3 } + fadeIn(tween(220)))
                                .togetherWith(fadeOut(tween(180)))
                        }
                        initialState == Screen.CHAT -> {
                            fadeIn(tween(200))
                                .togetherWith(slideOutHorizontally(tween(240)) { it / 3 } + fadeOut(tween(200)))
                        }
                        else -> {
                            fadeIn(tween(180)).togetherWith(fadeOut(tween(140)))
                        }
                    }.using(SizeTransform(clip = false))
                },
                label = "screen_transition",
            ) { targetScreen ->
                when (targetScreen) {
                    Screen.PAIR -> PairScreen(state, viewModel, isDark = isDark)
                    Screen.HOME -> HomeScreen(state, viewModel)
                    Screen.CHATS -> ChatsScreen(state, viewModel)
                    Screen.CHAT -> ChatScreen(state, viewModel)
                    Screen.SETTINGS -> SettingsScreen(state, viewModel)
                }
            }
        }
    }
}
