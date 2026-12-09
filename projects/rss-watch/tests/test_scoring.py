from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

from rss_watch import cli


class ScoringTests(unittest.TestCase):
    def test_job_ads_and_recycled_social_post_stay_out_of_slack(self) -> None:
        now = datetime.now(timezone.utc)
        items = [
            cli.FeedItem("Jobs", "Vice President, Distribution & New Revenue at The WNET Group",
                         "https://publicmedia.careers/companies/wnet/jobs/1", "", now),
            cli.FeedItem("Google News", "WMNF now hiring a general manager - WMNF",
                         "https://news.google.com/rss/articles/job", "", now),
            cli.FeedItem("Google News", "GREAT NEWS FOR NEWS! After an exceptionally tough year for public media, "
                         "Connie Ballmer donated $80 million to support NPR's future. - Instagram",
                         "https://news.google.com/rss/articles/ballmer", "", now),
            cli.FeedItem("WMNF", "WMNF welcomes Alex Worthey as new general manager",
                         "https://wmnf.org/worthey", "", now),
        ]
        _, candidates, _ = cli.dedupe_and_rank(
            items, now - timedelta(hours=1), True, set(), 10, 30, frozenset({"WMNF"}),
        )
        selected, _ = cli._slack_story_selection(candidates, [])
        self.assertEqual([item.link for item in selected], ["https://wmnf.org/worthey"])
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[1].source_hint_domain, "instagram.com")

    def test_same_story_variants_are_grouped_but_fcc_approval_is_separate(self) -> None:
        now = datetime.now(timezone.utc)
        items = [
            cli.FeedItem("Google News", "Czech public media workers strike against government funding overhaul plan - European Interest",
                         "https://news.google.com/rss/articles/strike", "", now),
            cli.FeedItem("Outlet", "Czech public television and radio workers go on strike over government funding overhaul",
                         "https://example.org/strike", "", now),
        ]
        _, candidates, _ = cli.dedupe_and_rank(items, now - timedelta(hours=1), True, set(), 10, 30)
        selected, duplicates = cli._slack_story_selection(candidates, [])
        self.assertEqual(duplicates, 1)
        self.assertEqual([item.link for item in selected], ["https://example.org/strike"])
        self.assertEqual(cli._slack_story_selection(candidates, [selected[0].title]), ([], 2))
        self.assertFalse(cli._same_story(
            cli._story_signature("PBS North Carolina proposes acquiring WTVI license"),
            cli._story_signature("FCC approves PBS North Carolina acquisition of WTVI license"),
        ))

    def test_station_roster_promotes_known_local_operational_news(self) -> None:
        stations = frozenset({"WYSU", "WMNF", "wisconsin public radio"})
        for title in (
            "Dominic Nardella Departs WNCX to Become WYSU Station Director",
            "WMNF welcomes Alex Worthey as new general manager",
            "Wisconsin Public Radio names new executive general manager",
            "WYSU announces layoffs",
            "WMNF goes dark",
        ):
            with self.subTest(title=title):
                score, reasons = cli._score_item(title, "", "example.test", None, stations)
                self.assertGreaterEqual(score, 8)
                self.assertIn("public-station-operations", reasons)
        for title in ("WNCX welcomes a new general manager", "WMNF announces its fall music lineup",
                      "Local nonprofit hires a new president - WMNF"):
            with self.subTest(title=title):
                _, reasons = cli._score_item(title, "", "news.google.com", None, stations)
                self.assertNotIn("public-station-operations", reasons)

    def test_wxpn_direct_appointment_wins_over_repost(self) -> None:
        now = datetime.now(timezone.utc)
        headline = "Jennifer Quainton Joins WXPN As Associate General Manager for Content Strategies"
        direct = cli.FeedItem("RadioInsight", headline, "https://radioinsight.com/wxpn", "", now)
        repost = cli.FeedItem(
            "Google News", f"{headline} University of Pennsylvania appointed Jennifer Quainton - Facebook",
            "https://news.google.com/rss/articles/wxpn", "", now,
        )
        _, candidates, _ = cli.dedupe_and_rank(
            [repost, direct], now - timedelta(hours=1), True, set(), 10, 30, frozenset({"WXPN"}),
        )
        selected, _ = cli._slack_story_selection(candidates, [])
        self.assertEqual([item.link for item in selected], [direct.link])

    def test_wxxi_expanded_leadership_role_qualifies(self) -> None:
        score, _ = cli._score_item(
            "WXXI Classical Host & Music Director Mona Seghatoleslami takes on expanded leadership role",
            "", "wxxi.org", None, frozenset({"WXXI"}),
        )
        self.assertGreaterEqual(score, 8)

    def test_unrelated_station_and_cable_stories_stay_out_of_slack(self) -> None:
        for title, summary, domain in (
            ("Gary Bryan & Lisa Stanley to Depart KRTH Mornings", "", "radioinsight.com"),
            ("Suggested Listening 2026: David Colagiovanni",
             "David Colagiovanni leaves the studio. Read more from WOUB.", "woub.org"),
            ("Haverhill Councilors Vote 5-4 To Pursue Building Ban Info During Water Crisis - WHAV",
             "WHAV reported on the crisis.", "news.google.com"),
            ("Current affairs presenters must avoid activities that could compromise PBS image, CEO tells court"
             " - The Malta Independent Online", "", "news.google.com"),
            ("KOCT Television to close after more than 40 years",
             "Federal funding for public media was also cut this year. KOCT is a public access station.",
             "thecoastnews.com"),
        ):
            with self.subTest(title=title):
                score, _ = cli._score_item(title, summary, domain, None, frozenset({"WHAV", "WOUB"}))
                self.assertLess(score, 5)

    def test_pbs_charlotte_departure_from_google_news_is_high_priority(self) -> None:
        title = "PBS Charlotte leader departs - https://www.thecharlotteledger.com/"
        score, reasons = cli._score_item(title, title, "news.google.com", None)
        self.assertGreaterEqual(score, 8)
        self.assertIn("active-reporting-north-carolina-pbs", reasons)

    def test_pbs_charlotte_combination_is_high_priority(self) -> None:
        title = "PBS North Carolina and WTVI PBS Charlotte announce agreement to combine organizations"
        score, reasons = cli._score_item(title, "", "example.test", None)
        self.assertGreaterEqual(score, 8)
        self.assertIn("active-reporting-north-carolina-pbs", reasons)

    def test_routine_pbs_charlotte_programming_is_not_promoted(self) -> None:
        title = "PBS Charlotte announces its fall programming schedule"
        score, reasons = cli._score_item(title, "", "example.test", None)
        self.assertLess(score, 5)
        self.assertNotIn("active-reporting-north-carolina-pbs", reasons)

    def test_active_woub_legal_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Ohio University is sued in federal court over sexual harassment allegations - WOUB Public Media",
            "",
            "news.google.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("active-reporting-woub", reasons)

    def test_active_reporting_person_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Caitlin Mohler files lawsuit against Ohio University",
            "The case concerns allegations involving WOUB.",
            "example.test",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("active-reporting-person", reasons)

    def test_routine_woub_story_is_not_promoted(self) -> None:
        score, reasons = cli._score_item(
            "WOUB announces its fall high school football schedule",
            "The station will carry games from schools across southeast Ohio.",
            "woub.org",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")
        self.assertNotIn("active-reporting-woub", reasons)

    def test_pbs_station_archive_legal_dispute_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "70 years of St. Louis history is stuck in a Denver data center, PBS station claims - The Denver Post",
            "",
            "news.google.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("public-media-legal-dispute", reasons)

    def test_callsign_station_sale_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "WSU considers sale of KWSU-TV license",
            "Washington State University may transfer the public television station to a buyer.",
            "news.wsu.edu",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("callsign+ownership-disposition", reasons)

    def test_public_radio_funding_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Public radio station faces federal funding cuts",
            "The station says layoffs are possible if CPB funding is reduced.",
            "localnews.example",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")

    def test_weak_brand_entertainment_story_is_low_priority(self) -> None:
        score, reasons = cli._score_item(
            "NPR Tiny Desk concert clip goes viral",
            "A musician shared a YouTube performance on TikTok.",
            "example.test",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")

    def test_radioink_lineup_item_is_not_promoted_by_html_attrs(self) -> None:
        score, reasons = cli._score_item(
            "Derek Fisher & Cody Decker Lead 97.1 The Fan’s LA Lineup",
            """<img align="left" alt="The Fan LA" />
            Audacy's new LA all-sports station, 97.1 The Fan (KNX-FM), has its opening lineup.""",
            "radioink.com",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")

    def test_pbs_programming_cuts_are_visible(self) -> None:
        score, reasons = cli._score_item(
            "Arkansas TV quietly prunes some PBS programming from lineup",
            "Arkansas TV is cutting PBS news programming to make room for shows filmed in Arkansas.",
            "arktimes.com",
            None,
        )

        self.assertGreaterEqual(score, 5)
        self.assertIn(reasons[0], {"maybe", "high"})
        self.assertIn("weak-brand+station-operations-disruption", reasons)

    def test_uwf_dropping_npr_headline_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "UWF Trustees Considering Dropping NPR",
            "",
            "ricksblog.biz",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("weak-brand+network-disaffiliation", reasons)

    def test_station_ending_pbs_affiliation_headline_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Vincennes University’s WVUT-TV to end PBS affiliation",
            "",
            "news.google.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("weak-brand+network-disaffiliation", reasons)

    def test_station_ending_affiliation_with_npr_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "College station ends its affiliation with NPR",
            "",
            "localnews.example",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("weak-brand+network-disaffiliation", reasons)

    def test_station_cutting_pbs_programming_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Local station cuts PBS programming from its schedule",
            "",
            "localnews.example",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("weak-brand+network-disaffiliation", reasons)

    def test_generic_funding_cuts_are_not_mislabeled_as_disaffiliation(self) -> None:
        _score, reasons = cli._score_item(
            "Federal funding cuts threaten NPR stations",
            "Local stations say the cuts could lead to layoffs.",
            "localnews.example",
            None,
        )

        self.assertNotIn("weak-brand+network-disaffiliation", reasons)

    def test_npr_source_attribution_is_not_mislabeled_as_disaffiliation(self) -> None:
        _score, reasons = cli._score_item(
            "She criticized the president during the shutdown. Now she's been put on leave - NPR",
            "",
            "news.google.com",
            None,
        )

        self.assertNotIn("weak-brand+network-disaffiliation", reasons)

    def test_npr_source_attribution_after_funding_drop_is_not_disaffiliation(self) -> None:
        _score, reasons = cli._score_item(
            "EPA speeds cleanup despite funding drop - NPR",
            "",
            "news.google.com",
            None,
        )

        self.assertNotIn("weak-brand+network-disaffiliation", reasons)

    def test_person_leaving_pbs_news_is_not_station_disaffiliation(self) -> None:
        _score, reasons = cli._score_item(
            "John Yang will leave PBS News",
            "",
            "news.google.com",
            None,
        )

        self.assertNotIn("weak-brand+network-disaffiliation", reasons)

    def test_music_industry_filing_item_is_not_promoted_by_html_attrs(self) -> None:
        score, reasons = cli._score_item(
            "Filing: music industry organizations oppose a proposed 43% increase to copyright fees",
            """<A HREF="https://www.musicbusinessworldwide.com/">Music Business Worldwide</A>
            A group of music industry organizations formally opposed a proposed fee increase.""",
            "mediagazer.com",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")

    def test_public_media_commentary_remains_visible(self) -> None:
        score, reasons = cli._score_item(
            "Commentary: Why public radio still matters after federal funding cuts",
            "The column argues that public radio remains essential for local journalism and civic life.",
            "example.test",
            None,
        )

        self.assertGreaterEqual(score, 5)
        self.assertIn(reasons[0], {"maybe", "high"})

    def test_public_media_leadership_change_remains_visible(self) -> None:
        score, reasons = cli._score_item(
            "VTDigger names Vermont public media executive Brendan Kinney as its new CEO",
            "The public media leader will become CEO of the nonprofit news outlet.",
            "news.google.com",
            None,
        )

        self.assertGreaterEqual(score, 5)
        self.assertIn(reasons[0], {"maybe", "high"})

    def test_public_media_appointment_without_ceo_term_remains_visible(self) -> None:
        score, reasons = cli._score_item(
            "Kimberly Adams Succeeds Brancaccio at APM’s Marketplace",
            "The public media program named Kimberly Adams as the new host.",
            "radioink.com",
            None,
        )

        self.assertGreaterEqual(score, 5)
        self.assertIn(reasons[0], {"maybe", "high"})

    def test_oeta_publicly_funded_broadcasting_veto_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Stitt vetoes OETA, objects to publicly funded broadcasting",
            "The governor objected to state support for the public television authority.",
            "oklahomavoice.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")

    def test_public_tv_operator_selection_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "2 organizations competing to run NJ public television",
            "A state process will determine who operates the public television service.",
            "subscriber.politicopro.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("public-media-operator-selection", reasons)

    def test_public_tv_franchise_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Montclair State will get N.J. public television franchise",
            "The university will take over public television after a competitive bidding process.",
            "newjerseyglobe.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("public-media-operator-selection", reasons)

    def test_weak_brand_rescue_governance_story_is_high_priority(self) -> None:
        score, reasons = cli._score_item(
            "Governor’s plan to save NJ PBS moves toward finish line - New Jersey Monitor",
            "Lawmakers are weighing a plan affecting the state public broadcaster.",
            "news.google.com",
            None,
        )

        self.assertGreaterEqual(score, 8)
        self.assertEqual(reasons[0], "high")
        self.assertIn("weak-brand+rescue-governance", reasons)

    def test_weak_brand_app_promo_with_free_language_stays_low_priority(self) -> None:
        score, reasons = cli._score_item(
            "Download the PBS KIDS Video app and explore America this summer! Always free.",
            "Watch videos with no ads.",
            "instagram.com",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")
        self.assertNotIn("weak-brand+rescue-governance", reasons)

    def test_generic_veto_story_without_public_media_context_is_low_priority(self) -> None:
        score, reasons = cli._score_item(
            "Governor vetoes tax credit bill",
            "Lawmakers may try to override the veto before the session ends.",
            "example.test",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")

    def test_social_source_public_media_commentary_is_not_suppressed(self) -> None:
        now = datetime.now(timezone.utc)
        items = [
            cli.FeedItem(
                feed_title="Google News",
                title="Commentary: National Public Radio deserves support after federal funding cuts - facebook.com",
                link="https://news.google.com/rss/articles/example?utm_source=x",
                summary="The post argues about public radio funding and local journalism.",
                published=now,
            )
        ]

        ranked, _all_ranked, _counts = cli.dedupe_and_rank(
            items=items,
            since=now - timedelta(hours=1),
            include_seen=True,
            seen_ids=set(),
            max_items=10,
            max_item_age_days=30,
        )

        self.assertEqual(len(ranked), 1)
        self.assertGreaterEqual(ranked[0].score, 5)
        self.assertIn(ranked[0].bucket, {"maybe", "high"})

    def test_direct_source_suppresses_matching_google_news_copy(self) -> None:
        now = datetime.now(timezone.utc)
        title = "Arkansas TV quietly prunes some PBS programming from lineup"
        items = [
            cli.FeedItem(
                feed_title="Arkansas Times",
                title=title,
                link="https://arktimes.com/arkansas-blog/2026/06/24/arkansas-tv-quietly-prunes-some-pbs-programming-from-lineup",
                summary="Arkansas TV is cutting PBS news programming.",
                published=now,
            ),
            cli.FeedItem(
                feed_title="PBS - Google News",
                title=f"{title} - Arkansas Times",
                link="https://news.google.com/rss/articles/example",
                summary="Arkansas TV is cutting PBS news programming.",
                published=now,
            ),
        ]

        ranked, all_ranked, _counts = cli.dedupe_and_rank(
            items=items,
            since=now - timedelta(hours=1),
            include_seen=True,
            seen_ids=set(),
            max_items=10,
            max_item_age_days=30,
        )

        self.assertEqual(len(ranked), 1)
        self.assertEqual(len(all_ranked), 1)
        self.assertEqual(ranked[0].domain, "arktimes.com")

    def test_technical_pbs_acronym_item_is_low_priority(self) -> None:
        score, reasons = cli._score_item(
            "PBS 4.2 Move groups and namespaces within a datastore for easier backup reorganization",
            "A Proxmox support forum thread about backup tooling.",
            "forum.example",
            None,
        )

        self.assertLess(score, 5)
        self.assertEqual(reasons[0], "low")
        self.assertNotIn("public-media-commentary", reasons)


if __name__ == "__main__":
    unittest.main()
