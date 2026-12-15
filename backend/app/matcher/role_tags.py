"""
Tags for the All roles page filters (1 Dec 2026).

Jane Doe wants to search every role herself, narrowing by more than
website. Each role gets, from its title, organisation, location, listing
text and (when the matcher has already read it) the full advert:

- role_type: one of ROLE_TYPES (first rule that matches, in order)
- causes:    cause areas the organisation works in (any number)
- skills:    skills the advert asks for (any number)
- regions:   UK regions, plus "Remote or UK-wide"
- pay:       "unpaid", "paid" or None when the advert doesn't say

Plain keyword rules, so it's free, instant and easy to adjust: add a
word to a list below and it applies on the next page load. It's a
browsing aid, not the matcher; the matcher still reads every advert in
full and scores it against the brief.
"""

from __future__ import annotations

import re
from typing import Optional


def _rx(*words: str) -> re.Pattern:
    return re.compile(r"\b(?:" + "|".join(words) + r")", re.IGNORECASE)


# Order matters: the first match wins.
ROLE_TYPES: list[tuple[str, re.Pattern]] = [
    # Chair only when the role IS the chair ("Chair", "Vice Chair", "Chair of
    # Trustees"), not "Trustee (Chair of the People Committee)".
    ("Chair or vice chair", re.compile(
        r"^\W*(?:(?:vice|deputy|co)[\s-]?)?chair(?:person|man|woman)?\b(?!\s+of\s+(?:the\s+)?\w+\s+committee)"
        r"|^\W*president\b|^\W*convener\b|\bchair of (?:the )?(?:board|trustees|council|governors|directors)",
        re.IGNORECASE,
    )),
    ("Treasurer or finance trustee", _rx(r"treasurer", r"finance trustee", r"trustee[^.]{0,20}financ", r"financ\w*[^.]{0,20}trustee", r"finance director \(?volunt")),
    ("Governor", _rx(r"governors?\b")),
    ("Non-executive director", _rx(r"non[\s-]?exec", r"\bneds?\b")),
    ("Trustee or board member", _rx(r"trustees?\b", r"board members?", r"board directors?", r"council members?", r"members? of (?:the )?(?:board|council)", r"trustee directors?")),
    ("Committee or panel member", _rx(r"committee", r"co[\s-]?opted", r"panel member", r"advisory (?:board|panel|group)", r"independent member", r"lay member")),
    ("Trustee or board member", _rx(r"directors?\b")),
]
OTHER_TYPE = "Other board role"

CAUSES: list[tuple[str, re.Pattern]] = [
    ("Children and young people", _rx(r"child", r"young people", r"youth", r"teenag", r"under[\s-]?18s?", r"family support", r"families")),
    ("Education and schools", _rx(r"education", r"schools?\b", r"college", r"universit(?!y (?:hospital|healthcare|teaching))", r"academ(?:y|ies)\b", r"literacy", r"learning\b(?! disab)", r"pupils?")),
    ("Health and hospitals", _rx(r"health(?!y)", r"hospital", r"\bnhs\b", r"hospice", r"cancer", r"medical", r"patients?", r"clinical", r"disease", r"stroke", r"diabetes", r"palliative")),
    ("Mental health and addiction", _rx(r"mental health", r"wellbeing", r"suicide", r"psychiatr", r"counselling", r"eating disorder", r"addiction", r"gambling", r"alcohol", r"substance misuse", r"drugs? (?:and|&) alcohol", r"recovery services")),
    ("Disability", _rx(r"disab", r"autis", r"deaf", r"blind", r"sight loss", r"visually impaired", r"wheelchair", r"neurodiver")),
    ("Older people", _rx(r"older people", r"elderly", r"dementia", r"later life", r"age uk", r"retire(?:d|ment) (?:community|living)")),
    ("Social care and carers", _rx(r"social care", r"care homes?", r"carers?\b", r"supported living", r"domiciliary")),
    ("Housing and homelessness", _rx(r"housing", r"homeless", r"rough sleep", r"tenants?", r"social landlord")),
    ("Poverty and communities", _rx(r"poverty", r"food ?banks?", r"community (?:centre|group|organisation|development)", r"debt advice", r"financial (?:hardship|insecurity|inclusion)", r"cost of living", r"deprivation", r"citizens advice")),
    ("Arts and culture", _rx(r"\barts?\b", r"theatre", r"music", r"dance", r"galler", r"festival", r"\bfilm", r"literature", r"opera", r"orchestra", r"creative")),
    ("Heritage and museums", _rx(r"heritage", r"museum", r"historic", r"archive", r"listed building", r"preservation")),
    ("Sport and recreation", _rx(r"sport", r"football", r"rugby", r"cricket", r"athletic", r"swim", r"leisure", r"physical activity", r"boxing", r"rowing")),
    ("Environment and animals", _rx(r"environment", r"climate", r"wildlife", r"nature\b", r"biodiversity", r"conservation", r"animal", r"sustainab", r"green space", r"rivers?\b", r"woodland")),
    ("International and humanitarian", _rx(r"international development", r"overseas", r"humanitarian", r"global south", r"africa", r"asia\b", r"developing countries", r"emergency relief")),
    ("Refugees and migration", _rx(r"refugee", r"asylum", r"migra")),
    ("Faith", _rx(r"church", r"faith", r"christian", r"muslim", r"islamic", r"jewish", r"diocese", r"mosque", r"synagogue", r"religio", r"cathedral", r"\bcofe\b", r"archbishop")),
    ("Justice, rights and equality", _rx(r"justice", r"prison", r"offend", r"human rights", r"equalit", r"domestic abuse", r"violence against", r"legal advice", r"advocacy", r"racial", r"anti[\s-]?racis")),
    ("Women, girls and LGBTQ+", _rx(r"women", r"girls", r"gender", r"lgbt", r"queer", r"trans\b")),
    ("Research and science", _rx(r"research", r"scien", r"medical research", r"innovation")),
    ("Professional and membership bodies", _rx(r"institute\b", r"institution of", r"royal college", r"professional body", r"membership (?:body|organisation)", r"association of", r"chartered")),
    ("Public bodies and NHS boards", _rx(r"nhs (?:foundation )?trust", r"integrated care", r"public body", r"regulator", r"government", r"arm'?s[\s-]length", r"local authority", r"council\b(?! member)")),
]

SKILLS: list[tuple[str, re.Pattern]] = [
    ("Finance and accounting", _rx(r"financ", r"accountan", r"treasurer", r"\baudit", r"aca\b", r"acca\b", r"cima\b", r"chartered accountant", r"investment", r"budget")),
    ("Legal", _rx(r"legal", r"lawyer", r"solicitor", r"barrister", r"\blaw\b", r"charity law")),
    ("HR and people", _rx(r"\bhr\b", r"human resources", r"people and culture", r"people & culture", r"employment law", r"workforce", r"organisational development")),
    ("Digital, data and technology", _rx(r"digital", r"technology", r"\bit\b(?= (?:experience|skills|background|systems))", r"\bdata\b", r"cyber", r"\btech\b", r"software")),
    ("Fundraising and income", _rx(r"fundrais", r"income generation", r"philanthrop", r"grant[\s-]making", r"donors?")),
    ("Marketing and communications", _rx(r"marketing", r"communications", r"\bcomms\b", r"\bpr\b", r"media\b", r"brand")),
    ("Safeguarding", _rx(r"safeguarding")),
    ("Clinical and medical", _rx(r"clinical", r"clinician", r"medical (?:background|expertise|professional)", r"\bdoctor", r"nurs(?:e|ing)", r"\bgp\b")),
    ("Property and estates", _rx(r"property", r"estates?\b", r"surveyor", r"capital (?:project|programme)", r"construction", r"buildings? (?:project|expertise)")),
    ("Governance and company secretarial", _rx(r"governance experience", r"company secretar", r"governance expertise", r"board experience")),
    ("Strategy and business", _rx(r"strateg", r"commercial", r"business development", r"entrepreneur", r"transformation")),
    ("Risk and audit", _rx(r"\brisk\b", r"audit and risk", r"audit & risk", r"compliance")),
    ("Policy and public affairs", _rx(r"policy", r"public affairs", r"campaign", r"influenc")),
    ("Lived experience", _rx(r"lived experience")),
]

REMOTE = "Remote or UK-wide"
REGIONS: list[tuple[str, re.Pattern]] = [
    ("London", _rx(r"london", r"camden", r"hackney", r"westminster", r"croydon", r"islington", r"lambeth", r"southwark", r"tower hamlets", r"newham", r"greenwich", r"lewisham", r"haringey", r"brent", r"ealing", r"barnet", r"wandsworth", r"kensington", r"hammersmith", r"enfield", r"harrow", r"barking", r"havering", r"redbridge", r"bromley", r"richmond upon thames", r"kingston upon thames", r"bow\b", r"canary wharf")),
    ("South East", _rx(r"south east", r"kent", r"surrey", r"sussex", r"brighton", r"oxford", r"reading", r"hampshire", r"berkshire", r"buckingham", r"milton keynes", r"guildford", r"woking", r"winchester", r"southampton", r"portsmouth", r"canterbury", r"isle of wight", r"maidstone", r"reigate", r"crawley", r"slough")),
    ("South West", _rx(r"south west", r"bristol", r"\bbath\b", r"devon", r"cornwall", r"somerset", r"dorset", r"exeter", r"plymouth", r"gloucester", r"wiltshire", r"swindon", r"bournemouth", r"cheltenham", r"torbay")),
    ("East of England", _rx(r"east of england", r"cambridge", r"norfolk", r"suffolk", r"essex", r"hertford", r"bedford", r"norwich", r"luton", r"peterborough", r"ipswich", r"colchester", r"chelmsford", r"st albans")),
    ("East Midlands", _rx(r"east midlands", r"nottingham", r"leicester", r"derby", r"lincoln", r"northampton", r"grantham", r"rutland", r"mansfield", r"chesterfield")),
    ("West Midlands", _rx(r"west midlands", r"midlands", r"birmingham", r"coventry", r"wolverhampton", r"stoke", r"worcester", r"hereford", r"shropshire", r"warwick", r"stratford[\s-]upon[\s-]avon", r"telford", r"walsall", r"dudley", r"solihull", r"staffordshire")),
    ("North West", _rx(r"north west", r"manchester", r"liverpool", r"lancashire", r"cumbria", r"chester\b", r"preston", r"bolton", r"stockport", r"cheshire", r"merseyside", r"blackpool", r"wigan", r"salford", r"lancaster", r"carlisle")),
    ("North East", _rx(r"north east", r"newcastle", r"sunderland", r"durham", r"teesside", r"middlesbrough", r"northumberland", r"gateshead", r"tyne", r"darlington", r"hartlepool")),
    ("Yorkshire and the Humber", _rx(r"yorkshire", r"leeds", r"sheffield", r"bradford", r"\byork\b", r"\bhull\b", r"humber", r"wakefield", r"harrogate", r"huddersfield", r"doncaster", r"rotherham", r"barnsley", r"halifax")),
    ("Scotland", _rx(r"scotland", r"scottish", r"edinburgh", r"glasgow", r"aberdeen", r"dundee", r"inverness", r"stirling", r"fife", r"falkirk", r"perth\b", r"govan", r"highlands")),
    ("Wales", _rx(r"wales", r"welsh", r"cardiff", r"swansea", r"newport", r"wrexham", r"gwynedd", r"bangor", r"powys", r"cymru")),
    ("Northern Ireland", _rx(r"northern ireland", r"belfast", r"derry", r"londonderry", r"antrim", r"armagh", r"tyrone")),
    (REMOTE, _rx(r"remote", r"online", r"virtual", r"uk[\s-]wide", r"national(?:ly)?\b", r"anywhere", r"flexible", r"home[\s-]based", r"zoom", r"teams meetings")),
]

_UNPAID = _rx(r"unremunerated", r"voluntary", r"volunteer", r"unpaid", r"expenses only", r"no remuneration", r"pro bono", r"not remunerated", r"honorary")
_PAID = _rx(r"£\s?\d[\d,.]*k?\s*(?:per|a|p\.?a|pa\b|per annum|annual|/)", r"per annum", r"per diem", r"per day", r"remuneration of", r"honorarium", r"daily rate", r"salary")


def _first(rules: list[tuple[str, re.Pattern]], text: str) -> Optional[str]:
    for name, rx in rules:
        if rx.search(text):
            return name
    return None


def _all(rules: list[tuple[str, re.Pattern]], text: str) -> list[str]:
    return [name for name, rx in rules if rx.search(text)]


def tag_role(
    *,
    title: str,
    charity: str = "",
    location: str = "",
    salary: str = "",
    listing: str = "",
    advert: str = "",
) -> dict:
    """Tags for one role. `listing` is the scraper's teaser; `advert` the
    full advert text when the matcher has read it."""
    body = " ".join(x for x in (listing, advert[:6000]) if x)
    everything = " ".join(x for x in (title, charity, body) if x)
    regions = _all(REGIONS, " ".join((location, title)))
    if not regions or regions == [REMOTE]:
        # No place in the location field: look at the opening of the advert.
        regions = sorted(set(regions) | set(_all(REGIONS, body[:600])), key=[r[0] for r in REGIONS].index)
    pay_text = " ".join((salary, title, body[:3000]))
    if salary and re.search(r"£\s?\d", salary):
        pay = "paid"
    elif _UNPAID.search(pay_text):
        pay = "unpaid"
    elif _PAID.search(pay_text):
        pay = "paid"
    else:
        pay = None
    return {
        "role_type": _first(ROLE_TYPES, title) or OTHER_TYPE,
        "causes": _all(CAUSES, everything),
        "skills": _all(SKILLS, " ".join((title, body))),
        "regions": regions,
        "pay": pay,
    }
