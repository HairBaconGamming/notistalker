from __future__ import annotations

from functools import lru_cache

LIGHT_PALETTE: dict[str, str] = {
    "bg_canvas": "#F1F5F9",
    "bg_surface": "#FFFFFF",
    "bg_elevated": "#FFFFFF",
    "bg_subtle": "#F8FAFC",
    "bg_hover": "#EAF0F6",
    "bg_sidebar": "#0D1526",
    "bg_sidebar_card": "#172236",
    "bg_sidebar_hover": "#1B2840",
    "bg_sidebar_active": "#0068FF",
    "text_sidebar": "#F8FAFC",
    "text_sidebar_muted": "#94A3B8",
    "border_sidebar": "#28354E",
    "text_primary": "#0F172A",
    "text_secondary": "#475569",
    "text_muted": "#5B6B7F",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "accent": "#0068FF",
    "accent_hover": "#0056D6",
    "accent_text": "#0056D6",
    "accent_soft": "#E6F0FF",
    "accent_border": "#B8D4FF",
    "conv_selected_bg": "#E6F0FF",
    "conv_selected_border": "#B8D4FF",
    "conv_unread_bg": "#F4F8FF",
    "mention_color": "#0068FF",
    "reaction_bg": "#F1F5F9",
    "reaction_border": "#DCE3EC",
    "unread_dot": "#DC2626",
    "unread_soft": "#FEE2E2",
    "unread_text": "#B91C1C",
    "success": "#16A34A",
    "success_soft": "#DCFCE7",
    "success_text": "#166534",
    "warning": "#D97706",
    "warning_soft": "#FEF3C7",
    "warning_border": "#FCD34D",
    "warning_text": "#92400E",
    "danger": "#DC2626",
    "danger_hover": "#B91C1C",
    "danger_soft": "#FEE2E2",
    "danger_text": "#991B1B",
    "media_video_soft": "#F3E8FF",
    "media_video_text": "#7E22CE",
    "bubble_bg": "#FFFFFF",
    "bubble_border": "#E5EAF2",
    "bubble_self_bg": "#E6F0FF",
    "bubble_self_border": "#B8D4FF",
    "bubble_unread_border": "#93C5FD",
    "bubble_recalled_bg": "#FFFBEB",
    "bubble_recalled_border": "#F59E0B",
    "quote_bg": "#F3F6FA",
    "scrollbar": "#CBD5E1",
    "scrollbar_hover": "#94A3B8",
}

DARK_PALETTE: dict[str, str] = {
    "bg_canvas": "#0F131A",
    "bg_surface": "#171C26",
    "bg_elevated": "#1E2430",
    "bg_subtle": "#1E2430",
    "bg_hover": "#2A3240",
    "bg_sidebar": "#0B0F15",
    "bg_sidebar_card": "#171C26",
    "bg_sidebar_hover": "#1E2430",
    "bg_sidebar_active": "#2563EB",
    "text_sidebar": "#F1F5F9",
    "text_sidebar_muted": "#94A3B8",
    "border_sidebar": "#2A3140",
    "text_primary": "#F1F5F9",
    "text_secondary": "#C4CBD6",
    "text_muted": "#94A3B8",
    "border": "#2B3342",
    "border_strong": "#3A4353",
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_text": "#60A5FA",
    "accent_soft": "#172E4F",
    "accent_border": "#2D4F7C",
    "conv_selected_bg": "#172E4F",
    "conv_selected_border": "#2D4F7C",
    "conv_unread_bg": "#1F2634",
    "mention_color": "#60A5FA",
    "reaction_bg": "#202633",
    "reaction_border": "#3A4353",
    "unread_dot": "#DC2626",
    "unread_soft": "#3B181C",
    "unread_text": "#FCA5A5",
    "success": "#22C55E",
    "success_soft": "#0E2D1C",
    "success_text": "#86EFAC",
    "warning": "#F59E0B",
    "warning_soft": "#2C1F0A",
    "warning_border": "#92580A",
    "warning_text": "#FCD34D",
    "danger": "#EF4444",
    "danger_hover": "#DC2626",
    "danger_soft": "#381418",
    "danger_text": "#FCA5A5",
    "media_video_soft": "#2E1B45",
    "media_video_text": "#D8B4FE",
    "bubble_bg": "#202633",
    "bubble_border": "#303848",
    "bubble_self_bg": "#172E4F",
    "bubble_self_border": "#2D4F7C",
    "bubble_unread_border": "#60A5FA",
    "bubble_recalled_bg": "#261E10",
    "bubble_recalled_border": "#D97706",
    "quote_bg": "#2B313E",
    "scrollbar": "#3A4353",
    "scrollbar_hover": "#4B5468",
}


def get_palette(theme: str = "light") -> dict[str, str]:
    return DARK_PALETTE if theme == "dark" else LIGHT_PALETTE


@lru_cache(maxsize=2)
def build_stylesheet(theme: str = "light") -> str:
    p = get_palette(theme)
    return f"""
QWidget {{
    color: {p['text_primary']};
    font-family: "Segoe UI Variable Text", "Segoe UI", "Inter", sans-serif;
    font-size: 13.5px;
}}
QMainWindow, QDialog {{
    background: {p['bg_canvas']};
}}
QWidget#RootCanvas, QWidget#PageContainer, QScrollArea, QWidget#ScrollHost,
QScrollArea#AiInnerScroll, QWidget#AiInnerScrollHost {{
    background: {p['bg_canvas']};
}}
QScrollArea#FeaturePanelScroll {{
    background: transparent;
    border: none;
}}
QScrollArea {{
    border: none;
}}

/* Sidebar */
QFrame#Sidebar {{
    background: {p['bg_sidebar']};
    border-right: 1px solid {p['border_sidebar']};
}}
QLabel#BrandTitle {{
    color: {p['text_sidebar']};
    font-size: 16.5px;
    font-weight: 700;
}}
QLabel#BrandSub {{
    color: {p['text_sidebar_muted']};
    font-size: 11px;
}}
QPushButton#NavButton {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: none;
    border-radius: 10px;
    padding: 10px 12px;
    text-align: left;
    font-weight: 500;
    font-size: 13.5px;
}}
QPushButton#NavButton:hover {{
    background: {p['bg_sidebar_hover']};
    color: {p['text_sidebar']};
}}
QPushButton#NavButton:checked {{
    background: {p['bg_sidebar_active']};
    color: #FFFFFF;
    font-weight: 600;
}}
QLabel#SidebarBadge {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: none;
    border-radius: 10px;
    padding: 0px 6px;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#SidebarBadgeUnread {{
    background: {p['unread_dot']};
    color: #FFFFFF;
    border: 1.5px solid rgba(255, 255, 255, 0.35);
    border-radius: 10px;
    padding: 0px 6px;
    font-size: 11px;
    font-weight: 700;
}}
QFrame#SidebarStatus {{
    background: {p['bg_sidebar_card']};
    border: 1px solid {p['border_sidebar']};
    border-radius: 12px;
}}
QFrame#SidebarStatusDivider {{
    background: rgba(148, 163, 184, 0.20);
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QFrame#SidebarGroupSeparator {{
    background: rgba(148, 163, 184, 0.16);
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QLabel#SidebarStatusTitle {{
    color: {p['text_sidebar']};
    font-size: 12.5px;
    font-weight: 600;
}}
QLabel#SidebarStatusSub {{
    color: {p['text_sidebar_muted']};
    font-size: 11px;
}}
QPushButton#ThemeButton {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: 1px solid {p['border_sidebar']};
    border-radius: 9px;
    padding: 8px 10px;
    font-size: 12.5px;
    text-align: left;
}}
QPushButton#ThemeButton:hover {{
    background: {p['bg_sidebar_hover']};
    color: {p['text_sidebar']};
}}
QPushButton#SidebarNavButton {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: none;
    border-radius: 10px;
    padding: 8px 11px;
    text-align: left;
    font-size: 13px;
    font-weight: 500;
}}
QPushButton#SidebarNavButton:hover {{
    background: {p['bg_sidebar_hover']};
    color: {p['text_sidebar']};
}}
QPushButton#SidebarNavButton:checked {{
    background: {p['bg_sidebar_active']};
    color: #FFFFFF;
    font-weight: 600;
}}
QLabel#SidebarGroupLabel {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    padding: 5px 11px 2px 11px;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: 0.6px;
}}
QPushButton#SidebarCollapseButton {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: none;
    border-radius: 8px;
    padding: 6px;
    min-width: 28px;
    min-height: 28px;
}}
QPushButton#SidebarCollapseButton:hover {{
    background: {p['bg_sidebar_hover']};
    color: {p['text_sidebar']};
}}
QPushButton#SidebarCollapseButton:focus {{
    border: 1.5px solid {p['accent_border']};
}}
QLabel#SidebarStatusPill, QFrame#SidebarStatusPill {{
    background: {p['bg_sidebar_card']};
    color: {p['text_sidebar']};
    border: 1px solid {p['border_sidebar']};
    border-radius: 10px;
    padding: 2px 7px;
    font-size: 10.5px;
    font-weight: 600;
}}
QLabel#SidebarSecurity, QFrame#SidebarSecurity {{
    background: transparent;
    color: {p['text_sidebar_muted']};
    border: none;
    font-size: 11px;
}}
QPushButton#ThemeSegment {{
    background: {p['bg_sidebar_card']};
    color: {p['text_sidebar_muted']};
    border: 1px solid {p['border_sidebar']};
    border-radius: 9px;
    padding: 5px 8px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#ThemeSegment:hover {{
    background: {p['bg_sidebar_hover']};
    color: {p['text_sidebar']};
}}
QPushButton#ThemeSegment:checked {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
    font-weight: 600;
}}
QPushButton#ThemeSegment:focus {{
    border: 1.5px solid {p['accent']};
}}

/* Typography */
QLabel#PageTitle {{
    font-size: 22px;
    font-weight: 700;
    color: {p['text_primary']};
}}
QLabel#SectionTitle {{
    font-size: 15px;
    font-weight: 600;
    color: {p['text_primary']};
}}
QLabel#Title {{
    font-size: 20px;
    font-weight: 700;
    color: {p['text_primary']};
}}
QLabel#Muted {{
    color: {p['text_muted']};
    font-size: 12.5px;
}}
QLabel#Mono {{
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    color: {p['text_secondary']};
}}
QLabel#MetricValue {{
    font-size: 20px;
    font-weight: 700;
    color: {p['text_primary']};
}}
QLabel#MetricValueSuccess {{
    font-size: 20px;
    font-weight: 700;
    color: {p['success']};
}}
QLabel#MetricValueWarning {{
    font-size: 20px;
    font-weight: 700;
    color: {p['warning']};
}}
QLabel#MetricValueDanger {{
    font-size: 20px;
    font-weight: 700;
    color: {p['danger']};
}}
QLabel#MetricSmall {{
    color: {p['text_primary']};
    font-size: 13px;
    font-weight: 600;
}}
QLabel#LimitTitle {{
    color: {p['text_primary']};
    font-size: 13px;
    font-weight: 600;
}}
QLabel#VerificationSuccess {{
    color: {p['success_text']};
    font-size: 12.5px;
    font-weight: 600;
}}
QLabel#VerificationDanger {{
    color: {p['danger_text']};
    font-size: 12.5px;
    font-weight: 600;
}}

/* Cards & Surfaces */
QFrame#Card {{
    background: {p['bg_surface']};
    border: 1px solid {p['border']};
    border-radius: 16px;
}}
QFrame#HeroStatusCard {{
    background: {p['bg_surface']};
    border: 1px solid {p['accent_border']};
    border-radius: 16px;
}}
QFrame#SubCard {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 11px;
}}
QFrame#SubCard[unread="true"] {{
    border: 1px solid {p['warning_border']};
    border-left: 3px solid {p['warning']};
}}
QFrame#ArchiveAnswerBox {{
    background: {p['bg_subtle']};
    border: 1px solid {p['accent_border']};
    border-left: 3px solid {p['accent']};
    border-radius: 10px;
}}
QFrame#EmptyStateBox {{
    background: {p['bg_subtle']};
    border: 1px dashed {p['border_strong']};
    border-radius: 12px;
}}
QFrame#DeviceRow {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QFrame#QrBox {{
    background: #FFFFFF;
    border: 1px solid {p['accent_border']};
    border-radius: 16px;
}}
QLabel#QrPlaceholder {{
    background: transparent;
    color: #0F172A;
    font-weight: 500;
}}
QLabel#KpiIconTile {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 17px;
    font-size: 14px;
    font-weight: 600;
}}
QLabel#KpiIconTile[tone="success"] {{
    background: {p['success_soft']};
    color: {p['success_text']};
    border-color: {p['success_soft']};
}}
QLabel#KpiIconTile[tone="accent"] {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
}}
QLabel#KpiIconTile[tone="warning"] {{
    background: {p['warning_soft']};
    color: {p['warning_text']};
    border-color: {p['warning_border']};
}}
QLabel#KpiIconTile[tone="neutral"] {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border-color: {p['border']};
}}
QWidget#MediaDistributionBar {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 5px;
    min-height: 8px;
    max-height: 8px;
}}
QLabel#MediaDistributionText {{
    color: {p['text_muted']};
    font-size: 11.5px;
}}
QLabel#MediaLegendSuccess {{
    background: transparent;
    color: {p['success_text']};
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#MediaLegendPending {{
    background: transparent;
    color: {p['accent_text']};
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#MediaLegendError {{
    background: transparent;
    color: {p['danger_text']};
    font-size: 11.5px;
    font-weight: 600;
}}
QFrame#WarningCard {{
    background: {p['warning_soft']};
    border: 1px solid {p['warning_border']};
    border-radius: 12px;
}}
QLabel#WarningText {{
    color: {p['warning_text']};
    font-size: 12.5px;
}}
QFrame#Divider {{
    background: {p['border']};
    max-height: 1px;
    min-height: 1px;
}}
QFrame#DateDividerLine {{
    background: {p['border']};
    min-height: 1px;
    max-height: 1px;
    border: none;
}}
QFrame#UnreadDividerLine {{
    background: {p['unread_dot']};
    min-height: 1px;
    max-height: 1px;
    border: none;
}}
QLabel#StepCircle {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 12px;
    font-size: 12px;
    font-weight: 700;
}}
QLabel#SecurityChip {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 11px;
    padding: 4px 10px;
    font-size: 11.5px;
    font-weight: 500;
}}

/* Badges */
QLabel#BadgeNeutral {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#BadgeSuccess {{
    background: {p['success_soft']};
    color: {p['success_text']};
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#BadgeWarning {{
    background: {p['warning_soft']};
    color: {p['warning_text']};
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#BadgeDanger {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#BadgeAccent {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 10px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#BadgeUnread {{
    background: {p['unread_dot']};
    color: #FFFFFF;
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 11px;
    font-weight: 700;
}}
QLabel#UnreadDotLabel {{
    background: {p['unread_dot']};
    border-radius: 4px;
    min-width: 8px;
    max-width: 8px;
    min-height: 8px;
    max-height: 8px;
}}
QLabel#UnreadMsgTag {{
    color: {p['unread_text']};
    background: {p['unread_soft']};
    border-radius: 8px;
    padding: 1px 7px;
    font-size: 10.5px;
    font-weight: 700;
}}
QLabel#DateDividerLabel {{
    color: {p['text_muted']};
    background: transparent;
    border: none;
    padding: 0px 12px;
    min-height: 28px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#UnreadDividerLabel {{
    color: {p['unread_text']};
    background: transparent;
    border: none;
    padding: 0px 12px;
    min-height: 30px;
    font-size: 11.5px;
    font-weight: 700;
}}
QLabel#MediaZoomBadge {{
    color: #FFFFFF;
    background: rgba(15, 23, 42, 0.86);
    border: 1px solid rgba(255, 255, 255, 0.24);
    border-radius: 9px;
    padding: 1px 6px;
    font-size: 10.5px;
    font-weight: 600;
}}

/* AI Settings Workspace */
QFrame#AiTopBar {{
    background: {p['bg_surface']};
    border-bottom: 1px solid {p['border']};
}}
QLabel#AiHeroIcon {{
    background: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
    border-radius: 12px;
}}
QLabel#AiCardIcon {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 9px;
}}
QLabel#AiCardIconAccent {{
    background: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
    border-radius: 9px;
}}
QFrame#AiScopeBar {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 11px;
}}
QFrame#AiScopeBar[scoped="true"] {{
    background: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
}}
QFrame#AiTabTrack {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QPushButton#AiSubTab {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 7px 14px;
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#AiSubTab:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QPushButton#AiSubTab:checked {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border-color: {p['border_strong']};
}}
QFrame#AiInnerTabBar {{
    background: transparent;
    border-bottom: 1px solid {p['border']};
}}
QPushButton#AiInnerTab {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    border-bottom: 2px solid transparent;
    border-radius: 0px;
    padding: 8px 4px;
    margin-right: 10px;
    font-size: 13px;
    font-weight: 600;
}}
QPushButton#AiInnerTab:hover {{
    color: {p['text_primary']};
}}
QPushButton#AiInnerTab:checked {{
    color: {p['accent_text']};
    border-bottom: 2px solid {p['accent']};
}}
QFrame#SettingToggleRow {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 11px;
}}
QFrame#SettingToggleRow:hover {{
    background: {p['bg_hover']};
    border-color: {p['border_strong']};
}}
QLabel#CommandChip {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 8px;
    padding: 3px 9px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#SummaryChip {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#SummaryChipAccent {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QScrollArea#MemoryToolScroll {{
    background: transparent;
    border: none;
}}
QWidget#MemoryPage, QWidget#MemoryStack, QWidget#MemoryMemberSplit, QWidget#MemoryToolHost {{
    background: transparent;
    border: none;
}}
QFrame#MemoryStatTile {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 10px;
}}
QLabel#MemoryStatValue {{
    color: {p['text_primary']};
    font-size: 18px;
    font-weight: 700;
}}
QLabel#MemoryStatLabel {{
    color: {p['text_muted']};
    font-size: 11px;
    font-weight: 600;
}}
QFrame#MemoryNavTrack {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QPushButton#MemorySectionTab {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 9px;
    padding: 6px 12px;
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#MemorySectionTab:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QPushButton#MemorySectionTab:checked {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border-color: {p['border_strong']};
}}
QFrame#MemoryCard {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-left: 3px solid {p['border_strong']};
    border-radius: 11px;
}}
QFrame#MemoryCard[pinned="true"] {{
    border-left: 3px solid {p['accent']};
}}
QFrame#MemoryCard[pending="true"] {{
    border-left: 3px solid {p['warning']};
}}
QFrame#MemoryCard[draft="true"] {{
    border: 1px dashed {p['accent_border']};
    border-left: 3px solid {p['accent']};
}}
QFrame#MemoryMemberRail {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QFrame#MemoryFooter {{
    background: {p['bg_surface']};
    border-top: 1px solid {p['border']};
}}
QListWidget#MemberProfileList {{
    background: transparent;
    color: {p['text_primary']};
    border: none;
    outline: none;
}}
QListWidget#MemberProfileList::item {{
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 8px;
}}
QListWidget#MemberProfileList::item:hover {{
    background: {p['bg_hover']};
}}
QListWidget#MemberProfileList::item:selected {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
}}
QScrollArea#MemoryProfileScroll {{
    background: transparent;
    border: none;
}}
QWidget#MemberProfileHost {{
    background: {p['bg_surface']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QPlainTextEdit#AiPromptEdit, QPlainTextEdit#AiPlaygroundLog, QPlainTextEdit#MemoryEditor {{
    background: {p['bg_subtle']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 10px 12px;
    font-size: 13px;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['text_primary']};
}}
QPlainTextEdit#AiPromptEdit:focus, QPlainTextEdit#MemoryEditor:focus {{
    border: 1.5px solid {p['accent']};
    background: {p['bg_surface']};
}}
QProgressBar#ArchiveIndexProgress {{
    background: {p['bg_hover']};
    border: none;
    border-radius: 3px;
    min-height: 6px;
    max-height: 6px;
    text-align: center;
    color: transparent;
}}
QProgressBar#ArchiveIndexProgress::chunk {{
    background: {p['accent']};
    border-radius: 3px;
}}

/* Buttons */
QPushButton {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 9px;
    padding: 8px 14px;
    font-weight: 500;
}}
QPushButton:hover {{
    background: {p['bg_subtle']};
    border-color: {p['text_muted']};
}}
QPushButton:pressed {{
    background: {p['bg_hover']};
}}
QPushButton:disabled {{
    color: {p['text_muted']};
    background: {p['bg_subtle']};
    border-color: {p['border']};
}}
QPushButton#Primary {{
    background: {p['accent']};
    border: 1px solid {p['accent']};
    color: #FFFFFF;
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: {p['accent_hover']};
    border-color: {p['accent_hover']};
}}
QPushButton#Primary:disabled {{
    background: {p['bg_hover']};
    border-color: {p['border']};
    color: {p['text_muted']};
}}
QPushButton#DangerOutline {{
    background: transparent;
    color: {p['danger']};
    border: 1px solid {p['danger']};
}}
QPushButton#DangerOutline:hover {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
}}
QPushButton#SmallAction {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#SmallAction:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
    border-color: {p['border_strong']};
}}
QPushButton#SmallAction:disabled {{
    color: {p['text_muted']};
    background: transparent;
}}
QPushButton#HeaderIconButton {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 5px 7px;
    min-width: 28px;
    min-height: 28px;
}}
QPushButton#HeaderIconButton:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
    border-color: {p['border_strong']};
}}
QPushButton#HeaderIconButton:checked {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
}}
QPushButton#FilterPill {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 12px;
    padding: 3px 10px;
    font-size: 11.5px;
    font-weight: 500;
}}
QPushButton#FilterPill:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QPushButton#FilterPill:checked {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
    font-weight: 600;
}}
QComboBox#ConversationStateFilter {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 12px;
    padding: 2px 24px 2px 9px;
    min-height: 22px;
    font-size: 11.5px;
    font-weight: 500;
}}
QComboBox#ConversationStateFilter:hover {{
    border-color: {p['text_muted']};
    color: {p['text_primary']};
}}
QPushButton#RecallPill {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 14px;
    padding: 5px 12px;
    font-size: 12px;
    font-weight: 500;
}}
QPushButton#RecallPill:checked {{
    background: {p['warning_soft']};
    color: {p['warning_text']};
    border-color: {p['warning_border']};
    font-weight: 600;
}}
QPushButton#AiTogglePill {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border_strong']};
    border-radius: 16px;
    padding: 6px 14px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#AiTogglePill:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
    border-color: {p['accent_border']};
}}
QPushButton#AiTogglePill:checked {{
    background: {p['success_soft']};
    color: {p['success_text']};
    border-color: {p['success']};
    font-weight: 700;
}}
QPushButton#FloatingPill {{
    background: {p['accent']};
    color: #FFFFFF;
    border: none;
    border-radius: 16px;
    padding: 7px 14px;
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#FloatingPill:hover {{
    background: {p['accent_hover']};
}}
QPushButton#PillAction {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 16px;
    padding: 8px 14px;
    font-size: 12.5px;
    font-weight: 600;
}}
QPushButton#PillAction:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
    border-color: {p['accent_border']};
}}
QPushButton#PillAction:pressed {{
    background: {p['accent_soft']};
}}
QPushButton#PillAction:disabled {{
    background: transparent;
    color: {p['text_muted']};
    border-color: {p['border']};
}}

/* Inputs */
QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox, QDateEdit {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 7px 11px;
    min-height: 20px;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['text_primary']};
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QComboBox:hover, QDateEdit:hover {{
    border-color: {p['text_muted']};
}}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus, QComboBox:on, QDateEdit:focus {{
    border: 1.5px solid {p['accent']};
}}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled, QDateEdit:disabled {{
    background: {p['bg_subtle']};
    color: {p['text_muted']};
    border-color: {p['border']};
}}
QComboBox {{
    padding: 7px 32px 7px 11px;
}}
QComboBox QLineEdit {{
    border: none;
    background: transparent;
    padding: 0px;
    margin: 0px;
    min-height: 0px;
}}
QComboBox QLineEdit:focus {{
    border: none;
}}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: top right;
    width: 28px;
    border: none;
    background: transparent;
}}
QComboBox::down-arrow {{
    image: none;
    width: 0px;
    height: 0px;
}}
QComboBox QAbstractItemView {{
    background: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 10px;
    padding: 4px;
    outline: none;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['accent_text']};
}}
QComboBox QAbstractItemView::item {{
    min-height: 30px;
    padding: 5px 10px;
    border-radius: 6px;
    color: {p['text_primary']};
    background: transparent;
}}
QComboBox QAbstractItemView::item:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QComboBox QAbstractItemView::item:selected {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}

/* Chat Workspace */
QFrame#ThreadSidebar {{
    background: {p['bg_surface']};
    border-right: 1px solid {p['border']};
}}
QScrollArea#FilterStripScroll, QWidget#FilterStripHost {{
    background: transparent;
    border: none;
}}
QFrame#ChatHeader {{
    background: {p['bg_surface']};
    border-bottom: 1px solid {p['border']};
}}
QLineEdit#ThreadSearchInput {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 6px 10px;
    font-size: 13px;
}}
QLineEdit#ThreadSearchInput:focus {{
    background: {p['bg_surface']};
    border: 2px solid {p['accent']};
    padding: 5px 9px;
}}
QListWidget#ConversationList {{
    background: {p['bg_surface']};
    border: none;
    outline: none;
    padding: 4px 6px;
}}
QFrame#MessageCard {{
    background: {p['bubble_bg']};
    border: 1px solid {p['bubble_border']};
    border-radius: 12px;
}}
QFrame#MessageCardUnread {{
    background: {p['bubble_bg']};
    border: 1.5px solid {p['bubble_unread_border']};
    border-radius: 12px;
}}
QFrame#MessageCardSelf {{
    background: {p['bubble_self_bg']};
    border: 1px solid {p['bubble_self_border']};
    border-radius: 12px;
}}
QFrame#MessageCardSelf[deliveryStatus="failed"] {{
    border: 1px solid {p['danger']};
}}
QFrame#MessageCardSelf[recalled="true"] {{
    border-left: 3px solid {p['warning']};
}}
QFrame#MessageCardRecalled {{
    background: {p['bubble_recalled_bg']};
    border: 1px solid {p['bubble_recalled_border']};
    border-left: 3px solid {p['bubble_recalled_border']};
    border-radius: 12px;
}}
QFrame#MessageCard[searchHighlight="true"],
QFrame#MessageCardUnread[searchHighlight="true"] {{
    background: {p['accent_soft']};
    border: 2px solid {p['accent']};
    border-radius: 12px;
}}
QFrame#MessageCardSelf[searchHighlight="true"] {{
    background: {p['accent_soft']};
    border: 2px solid {p['accent']};
    border-radius: 12px;
}}
QFrame#MessageCardRecalled[searchHighlight="true"] {{
    background: {p['warning_soft']};
    border: 2px solid {p['warning']};
    border-left: 4px solid {p['warning']};
    border-radius: 12px;
}}
QFrame#RecallBanner {{
    background: {p['warning_soft']};
    border: 1px solid {p['warning_border']};
    border-radius: 7px;
}}
QFrame#QuoteBox {{
    background: {p['quote_bg']};
    border: none;
    border-left: 3px solid {p['accent']};
    border-radius: 6px;
}}
QFrame#MediaCard {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 9px;
}}
QFrame#MediaImageTile {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QFrame#MediaStickerTile {{
    background: transparent;
    border: none;
}}
QLabel#MediaTileImage {{
    background: transparent;
    border-radius: 10px;
}}
QPushButton#MediaTileDownload, QPushButton#MediaTileRetry {{
    background: rgba(15, 23, 42, 0.88);
    color: #FFFFFF;
    border: 1px solid rgba(255, 255, 255, 0.28);
    border-radius: 9px;
    padding: 3px 8px;
    font-size: 10.5px;
    font-weight: 600;
}}
QPushButton#MediaTileDownload:hover, QPushButton#MediaTileRetry:hover {{
    background: {p['accent']};
    border-color: {p['accent']};
}}
QFrame#MediaVideoPlayer {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 5px;
}}
QWidget#MediaVideoSurface {{
    background: #0F172A;
    border-radius: 8px;
}}
QLabel#MediaVideoPlaceholder {{
    background: rgba(15, 23, 42, 0.72);
    color: #F8FAFC;
    border-radius: 8px;
    padding: 16px;
}}
QLabel#MediaVideoPoster {{
    background: #0F172A;
    border-radius: 8px;
}}
QLabel#MediaVideoTime {{
    color: {p['text_muted']};
    font-size: 10.5px;
}}
QSlider#MediaVideoSlider::groove:horizontal {{
    background: {p['border']};
    height: 4px;
    border-radius: 2px;
}}
QSlider#MediaVideoSlider::sub-page:horizontal {{
    background: {p['accent']};
    height: 4px;
    border-radius: 2px;
}}
QSlider#MediaVideoSlider::handle:horizontal {{
    background: {p['accent']};
    width: 10px;
    margin: -4px 0;
    border-radius: 5px;
}}
QLabel#MsgText {{
    font-size: 13.5px;
    line-height: 1.45;
}}
QLabel#MsgSender {{
    font-weight: 600;
    font-size: 12.5px;
}}
QLabel#MsgTime {{
    color: {p['text_muted']};
    font-size: 11px;
}}
QLabel#MsgReadState {{
    color: {p['text_muted']};
    font-size: 10.5px;
}}
QLabel#MsgDeliveryState {{
    color: {p['accent_text']};
    font-size: 10.5px;
}}
QLabel#MsgDeliveryState[status="failed"] {{
    color: {p['danger_text']};
    font-weight: 600;
}}
QLabel#MsgAiTag {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 7px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 700;
}}
QFrame#AiTypingBanner {{
    background: {p['accent_soft']};
    border-top: 1px solid {p['accent_border']};
}}
QLabel#AiTypingText {{
    background: transparent;
    color: {p['accent_text']};
    font-size: 12px;
    font-weight: 600;
}}
QFrame#ComposerAiStream {{
    background: {p['accent_soft']};
    border: 1px solid {p['accent_border']};
    border-radius: 10px;
}}
QLabel#ComposerAiBadge {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 7px;
    padding: 0px 6px;
    font-size: 10px;
    font-weight: 700;
}}
QLabel#ComposerAiTitle {{
    background: transparent;
    color: {p['accent_text']};
    font-size: 12px;
    font-weight: 700;
}}
QLabel#ComposerAiBody {{
    background: transparent;
    color: {p['text_secondary']};
    font-size: 12px;
}}
QPushButton#ComposerAiStop {{
    background: transparent;
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 8px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}}
QPushButton#ComposerAiStop:hover {{
    background: {p['bg_hover']};
}}
QPushButton#ComposerAiStop:disabled {{
    color: {p['text_muted']};
    border-color: {p['border']};
}}
QLabel#MsgRecallText {{
    color: {p['warning_text']};
    font-weight: 600;
    font-size: 11.5px;
}}
QLabel#QuoteSender {{
    font-weight: 700;
    font-size: 12px;
}}
QLabel#MediaTitle {{
    font-weight: 600;
    font-size: 13px;
}}
QLabel#MediaThumbPlaceholder, QLabel#QuoteThumbPlaceholder {{
    background: {p['bg_subtle']};
    border: 1px dashed {p['border']};
    border-radius: 8px;
    color: {p['text_muted']};
    font-size: 12px;
}}
QLabel#QuoteThumb {{
    background: rgba(0, 0, 0, 0.18);
    border-radius: 5px;
}}
QFrame#ImagePreviewToolbar {{
    background: {p['bg_surface']};
    border: 1px solid {p['border']};
    border-radius: 10px;
}}
QScrollArea#ImagePreviewScroll {{
    background: #0F172A;
    border-radius: 10px;
}}
QLabel#LoadingIndicator {{
    background: {p['bg_surface']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 9px;
    padding: 7px 11px;
    font-size: 12px;
}}
QLabel#ReactionPill {{
    background: {p['reaction_bg']};
    color: {p['text_primary']};
    border: 1px solid {p['reaction_border']};
    border-radius: 10px;
    padding: 1px 7px;
    font-size: 11px;
    font-weight: 600;
}}
QLabel#DateChip {{
    background: {p['bg_subtle']};
    color: {p['text_muted']};
    border: 1px solid {p['border']};
    border-radius: 11px;
    padding: 3px 12px;
    font-size: 11.5px;
    font-weight: 600;
}}
QLabel#ExtBadge, QLabel#ExtBadgeDefault, QLabel#ExtBadgePdf, QLabel#ExtBadgeDoc,
QLabel#ExtBadgeSheet, QLabel#ExtBadgeArchive, QLabel#ExtBadgeVideo {{
    border-radius: 7px;
    padding: 2px 5px;
    min-width: 32px;
    min-height: 22px;
    font-weight: 700;
    font-size: 11px;
}}
QLabel#ExtBadge, QLabel#ExtBadgeDefault {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
}}
QLabel#ExtBadgePdf {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
}}
QLabel#ExtBadgeDoc {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}
QLabel#ExtBadgeSheet {{
    background: {p['success_soft']};
    color: {p['success_text']};
}}
QLabel#ExtBadgeArchive {{
    background: {p['warning_soft']};
    color: {p['warning_text']};
}}
QLabel#ExtBadgeVideo {{
    background: {p['media_video_soft']};
    color: {p['media_video_text']};
}}
QSplitter::handle {{
    background: {p['border']};
    width: 1px;
}}

/* Conversation Search Overlay Drawer */
QFrame#ConversationSearchPanel {{
    background: {p['bg_surface']};
    border-left: 1px solid {p['border_strong']};
}}
QFrame#SearchPanelHeader {{
    background: {p['bg_surface']};
    border-bottom: 1px solid {p['border']};
}}
QPushButton#SearchIconButton {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 4px;
    min-width: 26px;
    min-height: 26px;
}}
QPushButton#SearchIconButton:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QLineEdit#SearchPanelInput {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 6px 10px;
    font-size: 13px;
}}
QLineEdit#SearchPanelInput:focus {{
    background: {p['bg_surface']};
    border: 1.5px solid {p['accent']};
}}
QComboBox#SearchFilterCombo {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 4px 24px 4px 8px;
    min-height: 22px;
    font-size: 12px;
}}
QDateEdit#SearchDateEdit {{
    background: {p['bg_subtle']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 3px 6px;
    min-height: 22px;
    font-size: 11.5px;
}}
QListWidget#SearchResultsList {{
    background: {p['bg_surface']};
    border: none;
    outline: none;
    padding: 4px 6px;
}}
QProgressBar#SearchProgress {{
    background: {p['bg_hover']};
    border: none;
    border-radius: 2px;
    min-height: 3px;
    max-height: 3px;
    color: transparent;
}}
QProgressBar#SearchProgress::chunk {{
    background: {p['accent']};
    border-radius: 2px;
}}
QFrame#SearchErrorBanner {{
    background: {p['danger_soft']};
    border: 1px solid {p['danger']};
    border-radius: 8px;
}}
QLabel#SearchErrorText {{
    background: transparent;
    color: {p['danger_text']};
    font-size: 12px;
}}
QFrame#SearchFooter {{
    background: {p['bg_surface']};
    border-top: 1px solid {p['border']};
}}

/* Desktop composer */
QWidget#ChatComposer {{
    background: {p['bg_surface']};
    border-top: 1px solid {p['border']};
}}
QFrame#ComposerToolbar {{
    background: transparent;
    border: none;
}}
QPushButton#ComposerButton {{
    background: transparent;
    color: {p['text_secondary']};
    border: none;
    border-radius: 8px;
    padding: 5px;
    min-width: 32px;
    min-height: 30px;
}}
QPushButton#ComposerButton:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QPushButton#ComposerButton:pressed {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}
QPushButton#ComposerButton:disabled {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
}}
QTextEdit#ComposerTextEdit {{
    background: {p['bg_subtle']};
    color: {p['text_primary']};
    border: 1px solid {p['border_strong']};
    border-radius: 12px;
    padding: 8px 10px;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['text_primary']};
}}
QTextEdit#ComposerTextEdit:focus {{
    border: 1px solid {p['accent']};
}}
QTextEdit#ComposerTextEdit:disabled {{
    background: {p['bg_subtle']};
    color: {p['text_muted']};
    border-color: {p['border']};
}}
QFrame#ComposerQuote {{
    background: {p['quote_bg']};
    border: none;
    border-left: 3px solid {p['accent']};
    border-radius: 7px;
}}
QLabel#ComposerQuoteText {{
    background: transparent;
    color: {p['text_secondary']};
    font-size: 12.5px;
}}
QScrollArea#ComposerAttachmentStrip {{
    background: transparent;
    border: none;
}}
QFrame#ComposerAttachment {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 9px;
}}
QLabel#ComposerAttachmentIcon {{
    background: transparent;
    border: none;
}}
QLabel#ComposerAttachmentName {{
    background: transparent;
    color: {p['text_primary']};
    border: none;
    font-size: 12px;
    font-weight: 600;
}}
QLabel#ComposerAttachmentMeta {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 10.5px;
}}
QPushButton#ComposerSend {{
    background: {p['accent']};
    color: #FFFFFF;
    border: 1px solid {p['accent']};
    border-radius: 19px;
    padding: 0px;
    min-width: 42px;
    min-height: 38px;
}}
QPushButton#ComposerSend:hover {{
    background: {p['accent_hover']};
    border-color: {p['accent_hover']};
}}
QPushButton#ComposerSend:pressed {{
    background: {p['accent_hover']};
}}
QPushButton#ComposerSend:disabled {{
    background: {p['bg_hover']};
    color: {p['text_muted']};
    border-color: {p['border']};
}}
QLabel#ComposerStatus {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 11.5px;
}}
QLabel#ComposerStatus[tone="accent"] {{
    color: {p['accent_text']};
}}
QLabel#ComposerStatus[tone="error"] {{
    color: {p['danger_text']};
}}
QDialog#ComposerEmojiPicker, QDialog#MentionPicker, QDialog#StickerPicker {{
    background: {p['bg_elevated']};
    border: 1px solid {p['border']};
}}
QPushButton#ComposerEmoji {{
    background: transparent;
    color: {p['text_primary']};
    border: none;
    border-radius: 7px;
    font-size: 20px;
    padding: 0px;
}}
QPushButton#ComposerEmoji:hover {{
    background: {p['bg_hover']};
}}
QLineEdit#ComposerSearch {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 9px;
    padding: 7px 10px;
}}
QLineEdit#ComposerSearch:focus {{
    border: 1px solid {p['accent']};
}}
QListWidget#MentionList {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 9px;
    outline: none;
}}
QListWidget#MentionList::item {{
    border-radius: 7px;
    padding: 7px 9px;
}}
QListWidget#MentionList::item:hover {{
    background: {p['bg_hover']};
}}
QListWidget#MentionList::item:selected {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}
QScrollArea#StickerScroll {{
    background: transparent;
    border: none;
}}
QWidget#StickerGrid {{
    background: transparent;
}}
QPushButton#StickerTile {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 11px;
    padding: 0px;
}}
QPushButton#StickerTile:hover {{
    background: {p['accent_soft']};
    border-color: {p['accent_border']};
}}
QLabel#StickerPreview {{
    background: transparent;
    border: none;
}}
QLabel#StickerCaption {{
    background: transparent;
    color: {p['text_secondary']};
    border: none;
    font-size: 11px;
}}
QWidget#StickerTabs {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 9px;
}}
QPushButton#StickerTab {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 7px;
    padding: 6px 10px;
    font-weight: 600;
}}
QPushButton#StickerTab:checked {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border-color: {p['border']};
}}
QScrollArea#StickerChoices {{
    background: transparent;
    border: none;
}}
QPushButton#StickerChoice {{
    background: {p['bg_surface']};
    color: {p['text_secondary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 5px 9px;
    font-weight: 600;
}}
QPushButton#StickerChoice:hover, QPushButton#StickerChoice:checked {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border-color: {p['accent_border']};
}}
QLabel#StickerStatus {{
    background: transparent;
    color: {p['text_secondary']};
    border: none;
    font-size: 11px;
}}
QLabel#StickerStatus[tone="error"] {{
    color: {p['danger']};
}}
QPushButton#StickerDelete {{
    background: {p['bg_surface']};
    color: {p['danger']};
    border: 1px solid {p['border']};
    border-radius: 7px;
    padding: 4px 7px;
}}
QPushButton#StickerDelete:hover {{
    background: {p['danger_soft']};
    border-color: {p['danger']};
}}
QWidget#StickerCreator {{
    background: transparent;
}}
QLabel#StickerDropZone {{
    background: {p['bg_subtle']};
    color: {p['text_secondary']};
    border: 1px dashed {p['border_strong']};
    border-radius: 10px;
    padding: 14px;
}}
QLabel#StickerCreatorPreview {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 12px;
}}
QLabel#StickerFileMeta {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 11.5px;
}}
QProgressBar#StickerProgress {{
    background: {p['bg_hover']};
    border: none;
    border-radius: 5px;
    min-height: 7px;
    max-height: 7px;
    text-align: center;
    color: transparent;
}}
QProgressBar#StickerProgress::chunk {{
    background: {p['accent']};
    border-radius: 5px;
}}
QLabel#StickerError {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
    border: 1px solid {p['danger']};
    border-radius: 8px;
    padding: 8px 10px;
}}
QLabel#StickerSendNote {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 11.5px;
}}
QFrame#StickerConfirm {{
    background: {p['danger_soft']};
    border: 1px solid {p['danger']};
    border-radius: 8px;
}}
QMenu#ComposerMoreMenu {{
    background: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 5px;
}}
QMenu#ComposerMoreMenu::item {{
    border-radius: 6px;
    padding: 7px 12px;
}}
QMenu#ComposerMoreMenu::item:selected {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}
QMenu#AccountMenu {{
    background: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 6px;
}}
QMenu#AccountMenu::item {{
    border-radius: 6px;
    padding: 7px 26px 7px 12px;
}}
QMenu#AccountMenu::item:selected {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
}}
QMenu#AccountMenu::item:disabled {{
    color: {p['text_muted']};
}}
QMenu#AccountMenu::separator {{
    height: 1px;
    background: {p['border']};
    margin: 5px 8px;
}}

QWidget#GroupMemberPanel {{
    background: {p['bg_surface']};
    border-left: 1px solid {p['border']};
}}
QFrame#MemberPanelHeader, QFrame#MemberFooter {{
    background: {p['bg_surface']};
    border: none;
}}
QWidget#MemberSearchWrap, QWidget#MemberContentHost, QWidget#MemberViewport {{
    background: {p['bg_surface']};
    border: none;
}}
QPushButton#MemberIconButton {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px;
}}
QPushButton#MemberIconButton:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QScrollArea#MemberScroll {{
    background: transparent;
    border: none;
}}
QFrame#MemberRow {{
    background: {p['bg_surface']};
    border: 1px solid {p['border']};
    border-radius: 9px;
}}
QFrame#MemberRow:hover {{
    background: {p['bg_subtle']};
    border-color: {p['accent_border']};
}}
QLabel#MemberName {{
    background: transparent;
    color: {p['text_primary']};
    border: none;
    font-weight: 650;
}}
QLabel#MemberNameMuted {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-weight: 500;
}}
QLabel#MemberUidBadge {{
    background: {p['bg_subtle']};
    color: {p['text_muted']};
    border: 1px solid {p['border']};
    border-radius: 8px;
    padding: 1px 6px;
    font-size: 10px;
    font-weight: 600;
}}
QLabel#MemberSection {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 11.5px;
    font-weight: 650;
    text-transform: uppercase;
}}
QLabel#MemberPurpose {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 8px;
    padding: 8px 10px;
}}
QLabel#MemberPartialBanner {{
    background: {p['warning_soft']};
    color: {p['warning_text']};
    border: 1px solid {p['warning_border']};
    border-radius: 8px;
    padding: 6px 9px;
    font-size: 11.5px;
}}
QLabel#MemberAdminBadge, QLabel#MemberPendingBadge {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 9px;
    padding: 2px 6px;
    font-size: 10px;
    font-weight: 600;
}}
QFrame#MemberWarningBanner {{
    background: {p['warning_soft']};
    border: 1px solid {p['warning_border']};
    border-radius: 8px;
}}
QLabel#MemberError {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
    border: 1px solid {p['danger']};
    border-radius: 8px;
    padding: 9px 10px;
}}
QProgressBar#MemberProgress {{
    background: {p['bg_hover']};
    border: none;
    border-radius: 5px;
    min-height: 7px;
    max-height: 7px;
}}
QProgressBar#MemberProgress::chunk {{
    background: {p['accent']};
    border-radius: 5px;
}}

QWidget#GroupBoardPanel {{
    background: {p['bg_surface']};
    border-left: 1px solid {p['border']};
}}
QDialog#PollDetailDialog {{
    background: {p['bg_surface']};
}}
QWidget#BoardContentHost, QWidget#BoardViewport {{
    background: {p['bg_canvas']};
    border: none;
}}
QFrame#BoardPanelHeader, QFrame#BoardFooter {{
    background: {p['bg_surface']};
    border: none;
}}
QFrame#BoardTabs {{
    background: {p['bg_subtle']};
    border-top: 1px solid {p['border']};
    border-bottom: 1px solid {p['border']};
}}
QPushButton#BoardTab {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 11.5px;
    font-weight: 600;
}}
QPushButton#BoardTab:checked {{
    background: {p['bg_surface']};
    color: {p['text_primary']};
    border-color: {p['border']};
}}
QPushButton#BoardIconButton {{
    background: transparent;
    color: {p['text_secondary']};
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 5px;
}}
QPushButton#BoardIconButton:hover {{
    background: {p['bg_hover']};
    color: {p['text_primary']};
}}
QScrollArea#BoardScroll {{
    background: transparent;
    border: none;
}}
QPushButton#BoardCard, QFrame#BoardCard {{
    background: {p['bg_elevated']};
    color: {p['text_primary']};
    border: 1px solid {p['border']};
    border-radius: 10px;
    padding: 0px;
    text-align: left;
}}
QPushButton#BoardCard:hover {{
    background: {p['bg_hover']};
    border-color: {p['accent_border']};
}}
QLabel#BoardCardTitle {{
    background: transparent;
    color: {p['text_primary']};
    border: none;
    font-size: 13px;
    font-weight: 650;
}}
QLabel#BoardCardKind {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 9.5px;
    font-weight: 700;
}}
QLabel#BoardCardMeta {{
    background: transparent;
    color: {p['text_muted']};
    border: none;
    font-size: 10.5px;
}}
QLabel#BoardStatus {{
    background: {p['accent_soft']};
    color: {p['accent_text']};
    border: 1px solid {p['accent_border']};
    border-radius: 9px;
    padding: 2px 7px;
    font-size: 10.5px;
    font-weight: 600;
}}
QLabel#BoardStatus[state="closed"], QLabel#BoardStatus[state="neutral"] {{
    background: {p['bg_hover']};
    color: {p['text_secondary']};
    border-color: {p['border']};
}}
QLabel#BoardError {{
    background: {p['danger_soft']};
    color: {p['danger_text']};
    border: 1px solid {p['danger']};
    border-radius: 8px;
    padding: 9px 10px;
}}
QProgressBar#BoardProgress {{
    background: {p['bg_hover']};
    border: none;
    border-radius: 5px;
    min-height: 7px;
    max-height: 7px;
}}
QProgressBar#BoardProgress::chunk {{
    background: {p['accent']};
    border-radius: 5px;
}}
QFrame#BoardPollOption {{
    background: {p['bg_subtle']};
    border: 1px solid {p['border']};
    border-radius: 8px;
}}

/* Toast Banner */
QFrame#ToastBanner {{
    background: {p['bg_sidebar']};
    border: 1px solid {p['border_sidebar']};
    border-radius: 10px;
}}
QLabel#ToastText {{
    color: #F8FAFC;
    font-size: 12.5px;
    font-weight: 500;
}}

/* ProgressBar */
QProgressBar {{
    background: {p['bg_subtle']};
    border: none;
    border-radius: 3px;
    max-height: 5px;
    min-height: 5px;
}}
QProgressBar::chunk {{
    background: {p['accent']};
    border-radius: 3px;
}}

/* Scrollbars */
QScrollBar:vertical {{
    background: transparent;
    width: 6px;
    margin: 2px 0px;
}}
QScrollBar::handle:vertical {{
    background: {p['scrollbar']};
    min-height: 28px;
    border-radius: 3px;
}}
QScrollBar::handle:vertical:hover {{
    background: {p['scrollbar_hover']};
}}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{
    height: 0px;
    background: transparent;
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 1px 2px;
}}
QScrollBar::handle:horizontal {{
    background: {p['scrollbar']};
    min-width: 28px;
    border-radius: 4px;
}}
QScrollBar::handle:horizontal:hover {{
    background: {p['scrollbar_hover']};
}}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {{
    width: 0px;
    background: transparent;
}}

/* Tooltip & MessageBox */
QToolTip {{
    background: {p['bg_sidebar']};
    color: #F8FAFC;
    border: 1px solid {p['border_sidebar']};
    border-radius: 6px;
    padding: 5px 8px;
    font-size: 12px;
}}
QMessageBox {{
    background: {p['bg_surface']};
}}
"""


APP_STYLE = build_stylesheet("light")
