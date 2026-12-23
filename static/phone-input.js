/* phone-input.js - reusable country code picker + phone input */
(function () {
  'use strict';

  var COUNTRIES = [
    { iso: 'IN', name: 'India', dial: '91' },
    { iso: 'US', name: 'United States', dial: '1' },
    { iso: 'GB', name: 'United Kingdom', dial: '44' },
    { iso: 'AE', name: 'United Arab Emirates', dial: '971' },
    { iso: 'SG', name: 'Singapore', dial: '65' },
    { iso: 'AF', name: 'Afghanistan', dial: '93' },
    { iso: 'AL', name: 'Albania', dial: '355' },
    { iso: 'DZ', name: 'Algeria', dial: '213' },
    { iso: 'AS', name: 'American Samoa', dial: '1684' },
    { iso: 'AD', name: 'Andorra', dial: '376' },
    { iso: 'AO', name: 'Angola', dial: '244' },
    { iso: 'AI', name: 'Anguilla', dial: '1264' },
    { iso: 'AG', name: 'Antigua and Barbuda', dial: '1268' },
    { iso: 'AR', name: 'Argentina', dial: '54' },
    { iso: 'AM', name: 'Armenia', dial: '374' },
    { iso: 'AW', name: 'Aruba', dial: '297' },
    { iso: 'AU', name: 'Australia', dial: '61' },
    { iso: 'AT', name: 'Austria', dial: '43' },
    { iso: 'AZ', name: 'Azerbaijan', dial: '994' },
    { iso: 'BS', name: 'Bahamas', dial: '1242' },
    { iso: 'BH', name: 'Bahrain', dial: '973' },
    { iso: 'BD', name: 'Bangladesh', dial: '880' },
    { iso: 'BB', name: 'Barbados', dial: '1246' },
    { iso: 'BY', name: 'Belarus', dial: '375' },
    { iso: 'BE', name: 'Belgium', dial: '32' },
    { iso: 'BZ', name: 'Belize', dial: '501' },
    { iso: 'BJ', name: 'Benin', dial: '229' },
    { iso: 'BM', name: 'Bermuda', dial: '1441' },
    { iso: 'BT', name: 'Bhutan', dial: '975' },
    { iso: 'BO', name: 'Bolivia', dial: '591' },
    { iso: 'BA', name: 'Bosnia and Herzegovina', dial: '387' },
    { iso: 'BW', name: 'Botswana', dial: '267' },
    { iso: 'BR', name: 'Brazil', dial: '55' },
    { iso: 'IO', name: 'British Indian Ocean Territory', dial: '246' },
    { iso: 'VG', name: 'British Virgin Islands', dial: '1284' },
    { iso: 'BN', name: 'Brunei', dial: '673' },
    { iso: 'BG', name: 'Bulgaria', dial: '359' },
    { iso: 'BF', name: 'Burkina Faso', dial: '226' },
    { iso: 'BI', name: 'Burundi', dial: '257' },
    { iso: 'KH', name: 'Cambodia', dial: '855' },
    { iso: 'CM', name: 'Cameroon', dial: '237' },
    { iso: 'CA', name: 'Canada', dial: '1' },
    { iso: 'CV', name: 'Cape Verde', dial: '238' },
    { iso: 'KY', name: 'Cayman Islands', dial: '1345' },
    { iso: 'CF', name: 'Central African Republic', dial: '236' },
    { iso: 'TD', name: 'Chad', dial: '235' },
    { iso: 'CL', name: 'Chile', dial: '56' },
    { iso: 'CN', name: 'China', dial: '86' },
    { iso: 'CX', name: 'Christmas Island', dial: '61' },
    { iso: 'CC', name: 'Cocos Islands', dial: '61' },
    { iso: 'CO', name: 'Colombia', dial: '57' },
    { iso: 'KM', name: 'Comoros', dial: '269' },
    { iso: 'CK', name: 'Cook Islands', dial: '682' },
    { iso: 'CR', name: 'Costa Rica', dial: '506' },
    { iso: 'HR', name: 'Croatia', dial: '385' },
    { iso: 'CU', name: 'Cuba', dial: '53' },
    { iso: 'CW', name: 'Curacao', dial: '599' },
    { iso: 'CY', name: 'Cyprus', dial: '357' },
    { iso: 'CZ', name: 'Czech Republic', dial: '420' },
    { iso: 'CD', name: 'Democratic Republic of the Congo', dial: '243' },
    { iso: 'DK', name: 'Denmark', dial: '45' },
    { iso: 'DJ', name: 'Djibouti', dial: '253' },
    { iso: 'DM', name: 'Dominica', dial: '1767' },
    { iso: 'DO', name: 'Dominican Republic', dial: '1809' },
    { iso: 'TL', name: 'East Timor', dial: '670' },
    { iso: 'EC', name: 'Ecuador', dial: '593' },
    { iso: 'EG', name: 'Egypt', dial: '20' },
    { iso: 'SV', name: 'El Salvador', dial: '503' },
    { iso: 'GQ', name: 'Equatorial Guinea', dial: '240' },
    { iso: 'ER', name: 'Eritrea', dial: '291' },
    { iso: 'EE', name: 'Estonia', dial: '372' },
    { iso: 'SZ', name: 'Eswatini', dial: '268' },
    { iso: 'ET', name: 'Ethiopia', dial: '251' },
    { iso: 'FK', name: 'Falkland Islands', dial: '500' },
    { iso: 'FO', name: 'Faroe Islands', dial: '298' },
    { iso: 'FJ', name: 'Fiji', dial: '679' },
    { iso: 'FI', name: 'Finland', dial: '358' },
    { iso: 'FR', name: 'France', dial: '33' },
    { iso: 'GF', name: 'French Guiana', dial: '594' },
    { iso: 'PF', name: 'French Polynesia', dial: '689' },
    { iso: 'GA', name: 'Gabon', dial: '241' },
    { iso: 'GM', name: 'Gambia', dial: '220' },
    { iso: 'GE', name: 'Georgia', dial: '995' },
    { iso: 'DE', name: 'Germany', dial: '49' },
    { iso: 'GH', name: 'Ghana', dial: '233' },
    { iso: 'GI', name: 'Gibraltar', dial: '350' },
    { iso: 'GR', name: 'Greece', dial: '30' },
    { iso: 'GL', name: 'Greenland', dial: '299' },
    { iso: 'GD', name: 'Grenada', dial: '1473' },
    { iso: 'GP', name: 'Guadeloupe', dial: '590' },
    { iso: 'GU', name: 'Guam', dial: '1671' },
    { iso: 'GT', name: 'Guatemala', dial: '502' },
    { iso: 'GG', name: 'Guernsey', dial: '44' },
    { iso: 'GN', name: 'Guinea', dial: '224' },
    { iso: 'GW', name: 'Guinea-Bissau', dial: '245' },
    { iso: 'GY', name: 'Guyana', dial: '592' },
    { iso: 'HT', name: 'Haiti', dial: '509' },
    { iso: 'HN', name: 'Honduras', dial: '504' },
    { iso: 'HK', name: 'Hong Kong', dial: '852' },
    { iso: 'HU', name: 'Hungary', dial: '36' },
    { iso: 'IS', name: 'Iceland', dial: '354' },
    { iso: 'ID', name: 'Indonesia', dial: '62' },
    { iso: 'IR', name: 'Iran', dial: '98' },
    { iso: 'IQ', name: 'Iraq', dial: '964' },
    { iso: 'IE', name: 'Ireland', dial: '353' },
    { iso: 'IM', name: 'Isle of Man', dial: '44' },
    { iso: 'IL', name: 'Israel', dial: '972' },
    { iso: 'IT', name: 'Italy', dial: '39' },
    { iso: 'CI', name: 'Ivory Coast', dial: '225' },
    { iso: 'JM', name: 'Jamaica', dial: '1876' },
    { iso: 'JP', name: 'Japan', dial: '81' },
    { iso: 'JE', name: 'Jersey', dial: '44' },
    { iso: 'JO', name: 'Jordan', dial: '962' },
    { iso: 'KZ', name: 'Kazakhstan', dial: '7' },
    { iso: 'KE', name: 'Kenya', dial: '254' },
    { iso: 'KI', name: 'Kiribati', dial: '686' },
    { iso: 'XK', name: 'Kosovo', dial: '383' },
    { iso: 'KW', name: 'Kuwait', dial: '965' },
    { iso: 'KG', name: 'Kyrgyzstan', dial: '996' },
    { iso: 'LA', name: 'Laos', dial: '856' },
    { iso: 'LV', name: 'Latvia', dial: '371' },
    { iso: 'LB', name: 'Lebanon', dial: '961' },
    { iso: 'LS', name: 'Lesotho', dial: '266' },
    { iso: 'LR', name: 'Liberia', dial: '231' },
    { iso: 'LY', name: 'Libya', dial: '218' },
    { iso: 'LI', name: 'Liechtenstein', dial: '423' },
    { iso: 'LT', name: 'Lithuania', dial: '370' },
    { iso: 'LU', name: 'Luxembourg', dial: '352' },
    { iso: 'MO', name: 'Macau', dial: '853' },
    { iso: 'MG', name: 'Madagascar', dial: '261' },
    { iso: 'MW', name: 'Malawi', dial: '265' },
    { iso: 'MY', name: 'Malaysia', dial: '60' },
    { iso: 'MV', name: 'Maldives', dial: '960' },
    { iso: 'ML', name: 'Mali', dial: '223' },
    { iso: 'MT', name: 'Malta', dial: '356' },
    { iso: 'MH', name: 'Marshall Islands', dial: '692' },
    { iso: 'MQ', name: 'Martinique', dial: '596' },
    { iso: 'MR', name: 'Mauritania', dial: '222' },
    { iso: 'MU', name: 'Mauritius', dial: '230' },
    { iso: 'YT', name: 'Mayotte', dial: '262' },
    { iso: 'MX', name: 'Mexico', dial: '52' },
    { iso: 'FM', name: 'Micronesia', dial: '691' },
    { iso: 'MD', name: 'Moldova', dial: '373' },
    { iso: 'MC', name: 'Monaco', dial: '377' },
    { iso: 'MN', name: 'Mongolia', dial: '976' },
    { iso: 'ME', name: 'Montenegro', dial: '382' },
    { iso: 'MS', name: 'Montserrat', dial: '1664' },
    { iso: 'MA', name: 'Morocco', dial: '212' },
    { iso: 'MZ', name: 'Mozambique', dial: '258' },
    { iso: 'MM', name: 'Myanmar', dial: '95' },
    { iso: 'NA', name: 'Namibia', dial: '264' },
    { iso: 'NR', name: 'Nauru', dial: '674' },
    { iso: 'NP', name: 'Nepal', dial: '977' },
    { iso: 'NL', name: 'Netherlands', dial: '31' },
    { iso: 'NC', name: 'New Caledonia', dial: '687' },
    { iso: 'NZ', name: 'New Zealand', dial: '64' },
    { iso: 'NI', name: 'Nicaragua', dial: '505' },
    { iso: 'NE', name: 'Niger', dial: '227' },
    { iso: 'NG', name: 'Nigeria', dial: '234' },
    { iso: 'NU', name: 'Niue', dial: '683' },
    { iso: 'NF', name: 'Norfolk Island', dial: '672' },
    { iso: 'KP', name: 'North Korea', dial: '850' },
    { iso: 'MK', name: 'North Macedonia', dial: '389' },
    { iso: 'MP', name: 'Northern Mariana Islands', dial: '1670' },
    { iso: 'NO', name: 'Norway', dial: '47' },
    { iso: 'OM', name: 'Oman', dial: '968' },
    { iso: 'PK', name: 'Pakistan', dial: '92' },
    { iso: 'PW', name: 'Palau', dial: '680' },
    { iso: 'PS', name: 'Palestine', dial: '970' },
    { iso: 'PA', name: 'Panama', dial: '507' },
    { iso: 'PG', name: 'Papua New Guinea', dial: '675' },
    { iso: 'PY', name: 'Paraguay', dial: '595' },
    { iso: 'PE', name: 'Peru', dial: '51' },
    { iso: 'PH', name: 'Philippines', dial: '63' },
    { iso: 'PL', name: 'Poland', dial: '48' },
    { iso: 'PT', name: 'Portugal', dial: '351' },
    { iso: 'PR', name: 'Puerto Rico', dial: '1787' },
    { iso: 'QA', name: 'Qatar', dial: '974' },
    { iso: 'CG', name: 'Republic of the Congo', dial: '242' },
    { iso: 'RE', name: 'Reunion', dial: '262' },
    { iso: 'RO', name: 'Romania', dial: '40' },
    { iso: 'RU', name: 'Russia', dial: '7' },
    { iso: 'RW', name: 'Rwanda', dial: '250' },
    { iso: 'BL', name: 'Saint Barthelemy', dial: '590' },
    { iso: 'SH', name: 'Saint Helena', dial: '290' },
    { iso: 'KN', name: 'Saint Kitts and Nevis', dial: '1869' },
    { iso: 'LC', name: 'Saint Lucia', dial: '1758' },
    { iso: 'MF', name: 'Saint Martin', dial: '590' },
    { iso: 'PM', name: 'Saint Pierre and Miquelon', dial: '508' },
    { iso: 'VC', name: 'Saint Vincent and the Grenadines', dial: '1784' },
    { iso: 'WS', name: 'Samoa', dial: '685' },
    { iso: 'SM', name: 'San Marino', dial: '378' },
    { iso: 'ST', name: 'Sao Tome and Principe', dial: '239' },
    { iso: 'SA', name: 'Saudi Arabia', dial: '966' },
    { iso: 'SN', name: 'Senegal', dial: '221' },
    { iso: 'RS', name: 'Serbia', dial: '381' },
    { iso: 'SC', name: 'Seychelles', dial: '248' },
    { iso: 'SL', name: 'Sierra Leone', dial: '232' },
    { iso: 'SX', name: 'Sint Maarten', dial: '1721' },
    { iso: 'SK', name: 'Slovakia', dial: '421' },
    { iso: 'SI', name: 'Slovenia', dial: '386' },
    { iso: 'SB', name: 'Solomon Islands', dial: '677' },
    { iso: 'SO', name: 'Somalia', dial: '252' },
    { iso: 'ZA', name: 'South Africa', dial: '27' },
    { iso: 'KR', name: 'South Korea', dial: '82' },
    { iso: 'SS', name: 'South Sudan', dial: '211' },
    { iso: 'ES', name: 'Spain', dial: '34' },
    { iso: 'LK', name: 'Sri Lanka', dial: '94' },
    { iso: 'SD', name: 'Sudan', dial: '249' },
    { iso: 'SR', name: 'Suriname', dial: '597' },
    { iso: 'SJ', name: 'Svalbard and Jan Mayen', dial: '47' },
    { iso: 'SE', name: 'Sweden', dial: '46' },
    { iso: 'CH', name: 'Switzerland', dial: '41' },
    { iso: 'SY', name: 'Syria', dial: '963' },
    { iso: 'TW', name: 'Taiwan', dial: '886' },
    { iso: 'TJ', name: 'Tajikistan', dial: '992' },
    { iso: 'TZ', name: 'Tanzania', dial: '255' },
    { iso: 'TH', name: 'Thailand', dial: '66' },
    { iso: 'TG', name: 'Togo', dial: '228' },
    { iso: 'TK', name: 'Tokelau', dial: '690' },
    { iso: 'TO', name: 'Tonga', dial: '676' },
    { iso: 'TT', name: 'Trinidad and Tobago', dial: '1868' },
    { iso: 'TN', name: 'Tunisia', dial: '216' },
    { iso: 'TR', name: 'Turkey', dial: '90' },
    { iso: 'TM', name: 'Turkmenistan', dial: '993' },
    { iso: 'TC', name: 'Turks and Caicos Islands', dial: '1649' },
    { iso: 'TV', name: 'Tuvalu', dial: '688' },
    { iso: 'VI', name: 'U.S. Virgin Islands', dial: '1340' },
    { iso: 'UG', name: 'Uganda', dial: '256' },
    { iso: 'UA', name: 'Ukraine', dial: '380' },
    { iso: 'UY', name: 'Uruguay', dial: '598' },
    { iso: 'UZ', name: 'Uzbekistan', dial: '998' },
    { iso: 'VU', name: 'Vanuatu', dial: '678' },
    { iso: 'VA', name: 'Vatican City', dial: '379' },
    { iso: 'VE', name: 'Venezuela', dial: '58' },
    { iso: 'VN', name: 'Vietnam', dial: '84' },
    { iso: 'WF', name: 'Wallis and Futuna', dial: '681' },
    { iso: 'EH', name: 'Western Sahara', dial: '212' },
    { iso: 'YE', name: 'Yemen', dial: '967' },
    { iso: 'ZM', name: 'Zambia', dial: '260' },
    { iso: 'ZW', name: 'Zimbabwe', dial: '263' },
    { iso: 'AX', name: 'Aland Islands', dial: '358' }
  ];

  var PREFERRED = ['IN', 'US', 'GB', 'AE', 'SG'];

  function isoToFlag(iso) {
    if (!iso || iso.length !== 2) return '';
    var codePoints = [];
    for (var i = 0; i < 2; i++) {
      codePoints.push(127397 + iso.toUpperCase().charCodeAt(i));
    }
    return String.fromCodePoint.apply(String, codePoints);
  }

  function digitsOnly(s) { return (s || '').replace(/\D/g, ''); }

  function normalizeNational(dial, national) {
    var n = digitsOnly(national);
    // strip leading trunk zeros (common). keep at least something if all zeros.
    n = n.replace(/^0+/, '');
    // If user pasted full number including dial code, strip it.
    if (dial && n.indexOf(dial) === 0 && n.length > dial.length + 3) {
      n = n.slice(dial.length);
      n = n.replace(/^0+/, '');
    }
    return n;
  }

  function formatNationalDisplay(dial, national) {
    var n = digitsOnly(national);
    if (!n) return '';
    // Simple grouping: 3-3-rest for readability; for short numbers just space chunks.
    if (n.length <= 4) return n;
    if (n.length <= 7) return n.slice(0, 3) + ' ' + n.slice(3);
    // 5-5 or 3-3-4 style depending on length
    if (n.length === 10) return n.slice(0, 5) + ' ' + n.slice(5);
    if (n.length === 11) return n.slice(0, 3) + ' ' + n.slice(3, 7) + ' ' + n.slice(7);
    return n.slice(0, 3) + ' ' + n.slice(3, 6) + ' ' + n.slice(6);
  }

  function getExample(dial) {
    var examples = { '91': '79835 82371', '1': '555 123 4567', '44': '7400 123456' };
    return examples[dial] || '123 456 7890';
  }

  function buildOrderedList() {
    var byIso = {};
    COUNTRIES.forEach(function (c) { byIso[c.iso] = c; });
    var out = [];
    var seen = {};
    PREFERRED.forEach(function (iso) {
      if (byIso[iso] && !seen[iso]) { out.push(byIso[iso]); seen[iso] = true; }
    });
    var rest = COUNTRIES.filter(function (c) { return !seen[c.iso]; }).slice();
    rest.sort(function (a, b) { return a.name.localeCompare(b.name); });
    return out.concat(rest);
  }

  var ORDERED = buildOrderedList();
  // Sort by dial length desc for longest-prefix matching
  var PREFERRED_RANK = {};
  PREFERRED.forEach(function (iso, i) { PREFERRED_RANK[iso] = i; });
  var BY_DIAL_DESC = COUNTRIES.slice().sort(function (a, b) {
    if (b.dial.length !== a.dial.length) return b.dial.length - a.dial.length;
    var ap = PREFERRED_RANK.hasOwnProperty(a.iso) ? PREFERRED_RANK[a.iso] : 999;
    var bp = PREFERRED_RANK.hasOwnProperty(b.iso) ? PREFERRED_RANK[b.iso] : 999;
    if (ap !== bp) return ap - bp;
    // Prefer US for NANP default when ambiguous
    if (a.dial === '1' && a.iso === 'US') return -1;
    if (b.dial === '1' && b.iso === 'US') return 1;
    return a.name.localeCompare(b.name);
  });

  function findByIso(iso) {
    iso = (iso || '').toUpperCase();
    for (var i = 0; i < COUNTRIES.length; i++) if (COUNTRIES[i].iso === iso) return COUNTRIES[i];
    return null;
  }

  function detectFromFullNumber(rawDigits) {
    var d = digitsOnly(rawDigits);
    if (!d) return null;
    for (var i = 0; i < BY_DIAL_DESC.length; i++) {
      var c = BY_DIAL_DESC[i];
      if (d.indexOf(c.dial) === 0) {
        var national = d.slice(c.dial.length);
        if (national.length >= 4 && national.length <= 14) {
          return { country: c, national: national };
        }
      }
    }
    return null;
  }

  function escapeHtml(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function mount(inputEl, opts) {
    if (!inputEl) throw new Error('PhoneInput.mount: inputEl required');
    opts = opts || {};
    var defaultIso = (opts.defaultCountry || 'IN').toUpperCase();
    var selected = findByIso(defaultIso) || findByIso('IN') || COUNTRIES[0];
    var onChangeCb = null;
    var isOpen = false;
    var activeIndex = -1;
    var filtered = ORDERED.slice();

    // Build structure
    var wrapper = document.createElement('div');
    wrapper.className = 'phone-input-wrap';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'phone-country-btn';
    btn.setAttribute('aria-haspopup', 'listbox');
    btn.setAttribute('aria-expanded', 'false');
    btn.setAttribute('aria-label', 'Select country code');
    var flagEl = document.createElement('span');
    flagEl.className = 'phone-country-flag';
    flagEl.setAttribute('aria-hidden', 'true');
    var dialEl = document.createElement('span');
    dialEl.className = 'phone-country-dial';
    var caret = document.createElement('span');
    caret.className = 'phone-country-caret';
    caret.setAttribute('aria-hidden', 'true');
    caret.innerHTML = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>';
    btn.appendChild(flagEl);
    btn.appendChild(dialEl);
    btn.appendChild(caret);

    var dropdown = document.createElement('div');
    dropdown.className = 'phone-country-dropdown';
    dropdown.style.display = 'none';
    var searchWrap = document.createElement('div');
    searchWrap.className = 'phone-country-search-wrap';
    var searchInput = document.createElement('input');
    searchInput.type = 'text';
    searchInput.className = 'phone-country-search';
    searchInput.placeholder = 'Search country or code';
    searchInput.setAttribute('aria-label', 'Search country');
    searchInput.autocomplete = 'off';
    searchWrap.appendChild(searchInput);
    var list = document.createElement('ul');
    list.className = 'phone-country-list';
    list.setAttribute('role', 'listbox');
    list.id = 'phone-country-list-' + Math.random().toString(36).slice(2, 8);
    btn.setAttribute('aria-controls', list.id);
    dropdown.appendChild(searchWrap);
    dropdown.appendChild(list);

    // Insert wrapper: replace input position
    var parent = inputEl.parentNode;
    parent.insertBefore(wrapper, inputEl);
    wrapper.appendChild(btn);
    wrapper.appendChild(inputEl);
    wrapper.appendChild(dropdown);

    // Adjust input
    inputEl.classList.add('phone-national-input');
    inputEl.setAttribute('inputmode', 'tel');
    inputEl.setAttribute('autocomplete', 'tel-national');
    // preserve original id

    function renderButton() {
      flagEl.textContent = isoToFlag(selected.iso);
      dialEl.textContent = '+' + selected.dial;
      btn.setAttribute('aria-label', 'Selected country: ' + selected.name + ' +' + selected.dial);
      inputEl.placeholder = getExample(selected.dial);
    }

    function renderList() {
      list.innerHTML = '';
      if (!filtered.length) {
        var empty = document.createElement('li');
        empty.className = 'phone-country-empty';
        empty.textContent = 'No matches';
        list.appendChild(empty);
        return;
      }
      filtered.forEach(function (c, idx) {
        var li = document.createElement('li');
        li.className = 'phone-country-option' + (c.iso === selected.iso && c.dial === selected.dial ? ' is-selected' : '') + (idx === activeIndex ? ' is-active' : '');
        li.setAttribute('role', 'option');
        li.setAttribute('data-iso', c.iso);
        li.setAttribute('data-dial', c.dial);
        li.id = list.id + '-opt-' + idx;
        li.setAttribute('aria-selected', c.iso === selected.iso && c.dial === selected.dial ? 'true' : 'false');
        li.innerHTML = '<span class="phone-country-option-flag" aria-hidden="true">' + escapeHtml(isoToFlag(c.iso)) + '</span>' +
          '<span class="phone-country-option-name">' + escapeHtml(c.name) + '</span>' +
          '<span class="phone-country-option-dial">+' + escapeHtml(c.dial) + '</span>';
        li.addEventListener('mousedown', function (e) { e.preventDefault(); selectCountry(c); });
        list.appendChild(li);
      });
    }
    function openDropdown() {
      if (isOpen) return;
      isOpen = true;
      filtered = ORDERED.slice();
      activeIndex = Math.max(0, filtered.findIndex(function (c) { return c.iso === selected.iso && c.dial === selected.dial; }));
      searchInput.value = '';
      dropdown.style.display = 'block';
      btn.setAttribute('aria-expanded', 'true');
      wrapper.classList.add('is-open');
      renderList();
      requestAnimationFrame(function () { searchInput.focus(); scrollActiveIntoView(); });
    }

    function closeDropdown() {
      if (!isOpen) return;
      isOpen = false;
      dropdown.style.display = 'none';
      btn.setAttribute('aria-expanded', 'false');
      wrapper.classList.remove('is-open');
      activeIndex = -1;
    }

    function scrollActiveIntoView() {
      var el = list.querySelector('.is-active');
      if (el && el.scrollIntoView) el.scrollIntoView({ block: 'nearest' });
    }

    function selectCountry(c) {
      selected = c;
      renderButton();
      closeDropdown();
      btn.focus();
      fireChange();
    }

    function updateFilter(q) {
      var term = (q || '').trim().toLowerCase();
      var termDigits = term.replace(/[^0-9]/g, '');
      if (!term) {
        filtered = ORDERED.slice();
      } else {
        filtered = ORDERED.filter(function (c) {
          var name = c.name.toLowerCase();
          var iso = c.iso.toLowerCase();
          var dial = c.dial;
          return name.indexOf(term) !== -1 || iso.indexOf(term) !== -1 || (termDigits && dial.indexOf(termDigits) === 0) || ('+' + dial).indexOf(term) !== -1;
        });
      }
      activeIndex = filtered.length ? 0 : -1;
      // keep selected in view if present
      for (var i = 0; i < filtered.length; i++) {
        if (filtered[i].iso === selected.iso && filtered[i].dial === selected.dial) { activeIndex = i; break; }
      }
      renderList();
    }

    var _suppressInputEvent = false;
    function fireChange(opts) {
      opts = opts || {};
      if (typeof onChangeCb === 'function') {
        try { onChangeCb(api.getValue()); } catch (e) {}
      }
      if (opts.dispatchInput) {
        var ev;
        try { ev = new Event('input', { bubbles: true }); } catch (e) { ev = document.createEvent('Event'); ev.initEvent('input', true, false); }
        inputEl.dispatchEvent(ev);
      }
    }

    btn.addEventListener('click', function (e) {
      e.preventDefault();
      if (isOpen) closeDropdown(); else openDropdown();
    });

    btn.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowDown' || e.key === 'Enter' || e.key === ' ') {
        e.preventDefault(); openDropdown();
      }
    });

    searchInput.addEventListener('input', function () { updateFilter(searchInput.value); });

    searchInput.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') { e.preventDefault(); closeDropdown(); btn.focus(); return; }
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        if (!filtered.length) return;
        activeIndex = Math.min(filtered.length - 1, activeIndex + 1);
        renderList(); scrollActiveIntoView();
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        if (!filtered.length) return;
        activeIndex = Math.max(0, activeIndex - 1);
        renderList(); scrollActiveIntoView();
        return;
      }
      if (e.key === 'Enter') {
        e.preventDefault();
        if (activeIndex >= 0 && filtered[activeIndex]) selectCountry(filtered[activeIndex]);
        return;
      }
      if (e.key === 'Tab') { closeDropdown(); }
    });

    document.addEventListener('mousedown', function (e) {
      if (!isOpen) return;
      if (wrapper.contains(e.target)) return;
      closeDropdown();
    });

    wrapper.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && isOpen) { closeDropdown(); btn.focus(); }
    });

    function handlePasteOrInputValue(val) {
      var raw = String(val || '');
      var trimmed = raw.trim();
      // Detect full international number on paste/input
      if (trimmed.charAt(0) === '+') {
        var d = digitsOnly(trimmed);
        var match = detectFromFullNumber(d);
        if (match) {
          selected = match.country;
          renderButton();
          return match.national;
        }
      }
      // Also detect if user typed/pasted digits starting with a known dial code
      var digits = digitsOnly(trimmed);
      if (digits.length > 10 && trimmed.charAt(0) !== '+') {
        // only auto-detect when it looks like a full intl number (longer than typical national)
        var match2 = detectFromFullNumber(digits);
        if (match2 && (digits.length >= (match2.country.dial.length + 7))) {
          // be conservative: only switch if it clearly includes dial code and differs from just national
          var nationalCandidate = digits.slice(match2.country.dial.length);
          if (nationalCandidate.length >= 6 && nationalCandidate.length <= 12) {
            selected = match2.country;
            renderButton();
            return nationalCandidate;
          }
        }
      }
      // Normal national input: strip spaces/dashes/leading 0
      return normalizeNational(selected.dial, trimmed);
    }

    inputEl.addEventListener('paste', function (e) {
      var text = (e.clipboardData && e.clipboardData.getData('text')) || '';
      if (!text) return;
      // only intercept when it looks like an intl number
      if (text.trim().charAt(0) === '+' || digitsOnly(text).length > 10) {
        e.preventDefault();
        var national = handlePasteOrInputValue(text);
        inputEl.value = formatNationalDisplay(selected.dial, national);
        fireChange();
      }
    });

    inputEl.addEventListener('input', function () {
      // Clean up formatting chars but keep cursor-friendly behavior simple
      var raw = inputEl.value;
      // if user types a leading +, try to detect
      if (raw.trim().charAt(0) === '+') {
        var nat = handlePasteOrInputValue(raw);
        // only reformat if detection happened
        var d = digitsOnly(raw);
        var match = detectFromFullNumber(d);
        if (match) { inputEl.value = formatNationalDisplay(selected.dial, nat); fireChange({dispatchInput:true}); return; }
      }
      // normalise: allow digits, spaces, dashes while typing
      var cleaned = raw.replace(/[^\d\s\-]/g, '');
      if (cleaned !== raw) {
        var pos = inputEl.selectionStart;
        inputEl.value = cleaned;
        try { inputEl.setSelectionRange(pos - 1, pos - 1); } catch (e) {}
      }
      fireChange();
    });

    inputEl.addEventListener('blur', function () {
      // format nicely on blur
      var nat = normalizeNational(selected.dial, inputEl.value);
      inputEl.value = nat ? formatNationalDisplay(selected.dial, nat) : '';
    });

    inputEl.addEventListener('focus', function () {
      // show raw-ish digits for easier editing? keep formatted but selectable
    });

    function getNationalDigits() {
      return normalizeNational(selected.dial, inputEl.value);
    }

    var api = {
      getE164: function () {
        var nat = getNationalDigits();
        if (!nat) return '';
        return selected.dial + nat;
      },
      getNational: function () { return getNationalDigits(); },
      getCountry: function () { return { iso: selected.iso, name: selected.name, dial: selected.dial }; },
      setValue: function (str) {
        var raw = String(str || '').trim();
        if (!raw) { inputEl.value = ''; return; }
        var digits = digitsOnly(raw);
        var match = detectFromFullNumber(digits);
        if (match) {
          selected = match.country;
          renderButton();
          inputEl.value = formatNationalDisplay(selected.dial, match.national);
        } else {
          // treat as national number for current/default country
          var nat = normalizeNational(selected.dial, digits);
          inputEl.value = nat ? formatNationalDisplay(selected.dial, nat) : '';
        }
        fireChange();
      },
      setCountry: function (iso) {
        var c = findByIso(iso);
        if (c) { selected = c; renderButton(); fireChange(); }
      },
      isValid: function () {
        var nat = getNationalDigits();
        var full = selected.dial + nat;
        return nat.length >= 6 && nat.length <= 14 && full.length >= 7 && full.length <= 15;
      },
      getValidationError: function () {
        var nat = getNationalDigits();
        if (!nat) return 'Enter a phone number.';
        if (nat.length < 6) return 'Phone number is too short.';
        if (nat.length > 14) return 'Phone number is too long.';
        var full = selected.dial + nat;
        if (full.length < 7 || full.length > 15) return 'Phone number length is invalid.';
        return '';
      },
      onChange: function (cb) { onChangeCb = cb; return api; },
      focus: function () { inputEl.focus(); },
      inputEl: inputEl,
      wrapperEl: wrapper
    };

    renderButton();
    // initial value parsing
    if (inputEl.value && inputEl.value.trim()) {
      api.setValue(inputEl.value);
    }

    // expose for testing
    inputEl._phoneInput = api;
    return api;
  }

  function isPossiblePhoneDigits(digits) {
    return digits.length >= 7 && digits.length <= 15;
  }

  window.PhoneInput = {
    mount: mount,
    _countries: COUNTRIES,
    _detectFromFullNumber: detectFromFullNumber,
    _normalizeNational: normalizeNational,
    _isoToFlag: isoToFlag,
    _isPossiblePhoneDigits: isPossiblePhoneDigits
  };
})();

