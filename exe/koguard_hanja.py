"""Build askdb/koguard_hanja.txt: common Hanja -> Korean (Hangul) readings.

The table is used to fix LLM answers that slip Chinese characters into Korean
text ('데이터를 分析합니다' -> '데이터를 분석합니다').

How it is made (stdlib only):

1. CURATED below: readings written by hand, grouped by reading, in the
   original (non-두음법칙) form (理 -> 리, 年 -> 년); MULTI fixes the order of
   readings of characters with several readings (most common first).
2. VARIANTS: simplified Chinese and Japanese shinjitai forms mapped to the
   traditional form whose readings they take.
3. KS X 1001 check: the 4,888 hanja of KS X 1001 (cp949 bytes 0xCAA1..0xFDFE)
   are sorted by Korean reading, a character appearing once per reading (the
   repeated slots decode to CJK Compatibility Ideographs). Every curated
   (char, reading) pair of a cp949 character is placed on a slot of that
   character; the placed anchors must have non-decreasing readings in slot
   order. Any pair that cannot be placed or breaks the order is reported and
   the script fails (fix the data and rerun).
4. Interpolation: a slot lying between two anchors with the same reading takes
   that reading.

Run:  python exe/koguard_hanja.py   (writes askdb/koguard_hanja.txt)
"""
from __future__ import annotations

import bisect
import pathlib
import sys
import unicodedata

OUT = pathlib.Path(__file__).resolve().parent.parent / "askdb" / "koguard_hanja.txt"

# reading: characters (whitespace ignored)
CURATED = """
가 家佳街可歌加價假架暇嘉嫁稼駕伽迦柯苛袈哥呵軻珂痂賈
각 各角脚閣却覺刻殼恪
간 干間看刊肝幹簡姦懇澗竿艮墾揀艱
갈 渴葛喝竭褐
감 甘減感敢監鑑勘堪憾柑疳瞰紺邯
갑 甲匣岬鉀閘
강 江降講強康剛鋼綱崗姜疆腔糠薑岡絳
개 介個改皆開槪蓋慨箇漑凱愾价芥塏丐疥鎧
객 客
갱 坑粳羹更
거 去巨居車擧距拒據渠遽鉅倨炬踞据
건 建乾件健巾虔鍵腱愆
걸 乞傑杰桀
검 儉劍檢瞼黔劒
겁 劫怯
게 揭憩偈
격 格擊激隔檄膈覡
견 犬見堅肩絹遣牽鵑甄繭
결 決結潔缺訣抉
겸 兼謙鎌箝
경 京景輕經庚耕敬驚慶競竟境鏡傾硬警徑卿頃瓊憬璟勁炅梗莖磬痙頸脛鯨坰擎逕更
계 癸季界計溪鷄系係戒械繼契桂啓階繫誡屆悸稽谿
고 古故固苦高考告枯姑庫孤鼓稿顧叩敲皐呱尻拷槁沽痼睾羔股膏菰藁袴誥辜錮雇杲
곡 曲穀谷哭梏鵠
곤 困坤昆崑棍袞鯤琨
골 骨汨
공 工功空共公孔供恭攻恐貢拱控鞏珙蚣
과 果課科過戈瓜誇寡菓跨鍋顆
곽 郭廓槨藿
관 官觀關館管貫慣冠寬款灌琯瓘串棺罐菅
괄 括刮恝适
광 光廣鑛狂匡曠壙桄胱筐
괘 卦掛罫
괴 怪塊愧壞乖傀槐魁拐
굉 宏紘肱轟
교 交校橋敎郊較巧矯僑喬嬌膠絞蛟驕咬嶠攪狡皎窖翹蕎轎餃鮫
구 九口求救究久句舊具俱區驅鷗苟拘狗丘懼龜構球邱玖矩寇柩歐毆溝灸舅衢謳購軀鉤仇嘔嫗廐枸垢臼
국 國菊局鞠麴鞫
군 君郡軍群窘裙
굴 屈窟掘堀
궁 宮弓窮躬穹
권 卷權勸券拳圈眷倦捲
궐 厥闕蹶獗
궤 軌机櫃潰詭饋
귀 貴歸鬼龜
규 叫規糾圭奎揆珪硅竅窺葵逵閨赳槻
균 均菌鈞筠龜
귤 橘
극 克極劇戟棘隙剋
근 近勤根斤僅謹筋槿瑾覲饉劤
금 金今禁錦禽琴衾襟擒檎芩衿
급 及給急級汲扱
긍 肯兢矜亘
기 己記起其期基氣技幾旣紀忌旗欺奇騎寄豈棄祈企畿飢器機岐淇琪璣箕耆騏驥麒冀嗜崎杞汽沂璂磯祁祇綺羈肌譏伎妓朞錡碁
긴 緊
길 吉佶拮桔姞
김 金
끽 喫
나 那奈拏拿儺懦娜
낙 諾
난 暖難煖
날 捺捏
남 南男楠湳
납 納衲
낭 娘囊
내 內乃耐奈
녀 女
년 年撚
념 念恬拈捻
녕 寧佞
노 怒奴努弩駑
농 農濃膿
뇌 腦惱
뇨 尿
눌 訥
뉴 紐鈕
능 能
니 泥尼
닉 匿溺
다 多茶
단 丹但單短端旦段壇檀斷團緞鍛湍簞蛋袒鄲
달 達撻疸
담 談淡潭擔譚膽澹曇湛痰聃覃
답 答畓踏遝
당 堂當唐糖黨塘撞棠螳檔
대 大代待對帶臺貸隊垈袋戴擡玳黛
댁 宅
덕 德悳
도 刀到度道島徒都圖倒挑桃跳逃渡陶途稻導盜塗禱堵屠悼掉搗棹淘滔濤燾睹萄覩賭蹈鍍
독 讀獨毒督篤瀆牘犢禿
돈 豚敦惇燉頓沌墩暾
돌 突乭
동 同洞童冬東動銅凍桐棟董憧疼瞳胴潼
두 斗豆頭杜痘兜逗讀
둔 鈍屯遁臀
득 得
등 等登燈騰藤謄鄧橙
라 羅裸懶癩螺邏喇
락 落樂洛絡酪駱烙珞
란 卵亂蘭欄爛瀾鸞丹
랄 剌辣
람 覽藍濫嵐攬籃纜
랍 拉臘蠟
랑 浪郞朗廊狼琅瑯
래 來崍萊徠
랭 冷
략 略掠
량 良兩量涼梁糧諒亮樑粱輛倆
려 旅麗慮勵呂廬侶黎礪閭驪戾濾
력 力歷曆礫轢瀝
련 連練鍊憐聯戀蓮煉璉輦漣鏈
렬 列烈裂劣冽洌
렴 廉斂簾濂殮
렵 獵
령 令領嶺零靈玲鈴齡囹伶逞鴒
례 例禮隸隷
로 路露老勞爐魯盧鷺擄櫓蘆虜
록 綠祿錄鹿麓碌
론 論
롱 弄籠聾瓏隴壟
뢰 雷賴賂儡牢
료 料了僚療遼寮瞭聊燎廖
룡 龍
루 屢樓累淚漏壘陋婁
류 柳留流類硫謬劉溜瘤琉
륙 六陸戮
륜 倫輪崙淪綸侖
률 律栗率慄
륭 隆
륵 勒肋
름 凜
릉 陵凌稜綾菱
리 里理利梨李吏離裏履痢俚莉璃籬罹釐裡
린 隣鱗麟吝燐藺璘
림 林臨淋琳霖
립 立笠粒
마 馬麻磨摩魔痲碼
막 莫幕漠膜
만 萬晩滿慢漫蠻娩灣輓蔓卍挽瞞鰻
말 末抹沫襪
망 亡忙忘望茫妄罔網芒
매 每買賣妹梅埋媒魅枚煤罵邁昧
맥 麥脈貊陌驀
맹 孟猛盟盲萌
멱 冪覓
면 免勉面眠綿冕棉沔緬麵
멸 滅蔑
명 名命明鳴銘冥溟皿螟酩
몌 袂
모 母毛暮某謀模貌募慕冒侮摸牟謨帽矛耗茅
목 木目牧睦穆沐
몰 沒歿
몽 夢蒙朦
묘 卯妙苗廟墓描錨昴猫杳渺
무 戊茂武務無舞貿霧撫畝拇憮誣巫毋
묵 墨默
문 門問聞文紋汶紊蚊雯們
물 勿物
미 米未味美尾迷微眉渼薇彌媚嵋靡謎
민 民敏憫閔旻玟珉悶
밀 密蜜謐
박 泊拍迫朴博薄舶剝搏撲樸箔粕縛膊雹駁珀
반 反飯半般盤班返叛伴畔頒潘磐拌搬攀斑槃泮礬絆蟠
발 發拔髮渤潑跋醱鉢勃撥魃
방 方房防放訪芳傍妨倣邦坊彷昉龐榜肪膀謗旁尨紡幫
배 拜杯倍培配排輩背胚裵徘湃焙盃賠陪北
백 白百伯柏帛魄佰
번 番煩繁飜藩蕃燔磻樊
벌 伐罰閥筏
범 凡犯範汎帆氾梵泛范
법 法琺
벽 壁碧僻劈擘璧癖闢
변 變辯辨邊卞弁便
별 別瞥鱉鼈
병 丙病兵竝屛幷倂炳柄秉昞昺甁餠騈
보 保步報普譜補寶堡甫輔菩洑潽布
복 福伏服復腹複卜覆馥僕輻鰒匐
본 本
볼 乶
봉 奉逢峯蜂封鳳俸捧棒烽蓬鋒縫
부 夫扶父富部婦否浮付符附府腐負副簿赴賦孵斧敷膚芙俯剖咐埠傅溥腑訃釜阜駙鳧不復
북 北
분 分紛粉奔墳憤奮噴忿扮盆焚糞芬雰汾
불 不佛弗拂彿
붕 朋崩鵬棚硼繃
비 比非悲飛鼻備批卑婢碑妃肥秘費庇枇琵扉譬丕匕匪憊斐榧沸泌痺砒秕緋翡脾臂蜚裨誹鄙毘毗否
빈 貧賓頻彬斌濱嬪檳殯浜瀕牝
빙 氷聘憑騁
사 四巳士仕寺史使舍射謝師死私絲思事司詞蛇捨邪賜斜詐社沙似査寫辭斯祀泗砂糸紗娑徙奢嗣赦乍些伺俟唆柶梭瀉獅祠肆莎蓑裟飼駟麝篩
삭 削朔索數
산 山產散算酸傘珊刪汕疝蒜
살 殺撒薩
삼 三森蔘杉衫滲芟參
삽 揷澁颯
상 上尙常賞商相霜想傷喪嘗裳詳祥床象像桑狀償庠箱翔爽湘觴
쌍 雙
새 塞璽賽
색 色索嗇穡塞
생 生牲甥省笙
서 西序書暑敍徐庶恕署緖誓逝抒瑞舒犀胥嶼曙棲壻黍鋤薯
석 夕石昔惜席析釋碩奭汐晳錫潟蓆淅
선 先仙線鮮善船選宣旋禪扇渲瑄璇璿繕羨腺膳蟬詵銑煽癬單
설 說設舌雪卨薛楔屑泄洩渫褻
섬 殲纖蟾閃陝暹
섭 涉攝燮葉
성 姓性成城誠盛省星聖聲晟珹娍瑆惺醒宬
세 世洗稅細勢歲貰說
소 小少所消素笑召昭蘇騷燒訴掃疏蔬沼炤紹邵韶巢遡嘯塑宵搔梳瀟瘙簫蕭逍銷
속 俗速續束粟屬涑贖
손 孫損遜巽蓀
솔 率
송 松送頌訟誦宋淞悚
쇄 刷鎖灑碎殺
쇠 衰釗
수 水手受授首守收誰須雖愁樹壽數修秀囚需帥殊隨輸獸睡遂垂搜洙琇銖粹穗繡隋髓袖嗽嫂岫峀戍漱燧狩璲瘦綏綬羞茱蒐藪讐邃酬銹隧鬚竪宿
숙 叔淑宿孰熟肅塾琡璹夙菽
순 順純旬殉盾循脣瞬巡洵珣荀筍舜淳錞醇馴諄詢
술 戌述術鉥
숭 崇嵩崧
슬 瑟膝虱
습 習拾濕襲褶
승 乘承勝升昇僧丞繩蠅陞
시 市示是時詩視施試始矢侍柴恃匙媤屍弑猜翅諡豺嘶
식 食式植識息飾殖湜軾蝕拭埴熄寔
신 身申神臣信辛新伸晨愼紳腎薪迅訊娠宸燼莘蜃辰
실 失室實悉
심 心甚深尋審沁瀋沈
십 十什拾
씨 氏
아 兒我牙芽雅亞阿餓衙啞娥峨俄鴉莪訝
악 惡岳樂握堊嶽渥顎鄂鍔鰐愕
안 安案顔眼岸雁鞍晏按
알 謁斡軋閼
암 暗巖癌庵岩菴闇
압 壓押鴨狎
앙 仰央殃鴦昂秧怏
애 愛哀涯崖碍艾隘靄曖埃
액 液厄額扼掖腋縊
앵 櫻鶯鸚
야 也夜野耶冶惹爺倻揶椰若
약 弱若約藥躍
양 羊洋養揚陽讓壤樣楊襄孃恙攘瘍癢禳釀
어 魚漁於語御圄瘀禦
억 億憶抑臆
언 言焉諺彦偃堰
얼 孼蘖
엄 嚴奄俺掩儼淹
업 業
여 余餘如汝與予輿歟
역 亦易逆譯驛役疫域繹
연 然煙硏延燃燕沿鉛宴軟演緣衍姸淵娟涓筵鳶捐椽沇吮嚥
열 熱悅閱說
염 炎染鹽閻艶焰厭
엽 葉燁曄
영 永英迎榮泳詠營影映暎瑛盈嬰穎纓瀛楹渶
예 藝豫譽銳預叡睿濊芮曳裔詣穢隸
오 五吾悟午誤烏汚嗚娛傲奧梧吳伍墺寤懊敖晤澳熬獒蜈鼇惡
옥 玉屋獄沃鈺
온 溫穩瑥媼縕蘊
올 兀
옹 翁擁甕雍邕壅癰
와 瓦臥渦蛙蝸訛窩
완 完緩玩婉宛浣莞琓琬腕頑阮碗
왈 曰
왕 王往旺汪枉
왜 倭歪矮
외 外畏猥巍
요 要腰搖遙謠曜堯耀妖姚擾樂夭窈窯繞饒拗
욕 欲浴慾辱褥
용 用勇容庸溶熔瑢蓉鎔茸踊湧聳涌傭俑傛
우 于宇右牛友雨憂又尤遇羽郵愚偶優佑祐禹瑀寓堣隅迂釪嵎芋藕虞雩
욱 旭昱煜郁頊彧
운 云雲運韻耘芸澐暈殞隕
울 鬱蔚
웅 雄熊
원 元原願遠園怨圓員源援院苑袁媛瑗垣嫄洹猿轅鴛沅
월 月越鉞
위 位危爲偉威胃謂圍緯衛違委慰僞尉韋瑋渭魏萎葦
유 由油酉有猶唯遊柔遺幼幽惟維乳儒裕誘愈悠庾侑兪喩宥揄楡游濡癒臾萸諛諭踰蹂釉攸柚
육 肉育毓堉
윤 閏潤允尹胤鈗
율 聿
융 融戎絨
은 恩銀隱殷垠誾慇
을 乙
음 音吟飮陰淫蔭
읍 邑泣揖
응 應凝膺鷹
의 衣依義議矣醫意宜儀疑誼毅擬椅倚懿
이 二貳以已耳而異移夷伊珥怡姨爾痍肄苡餌弛彝易
익 益翼翊翌瀷
인 人引仁因忍認寅印刃姻咽湮茵蚓靭
일 一日壹逸溢佾鎰馹
임 壬任賃姙稔恁荏
입 入
잉 剩孕仍
자 子字自者姉慈玆紫資姿恣刺磁雌諮炙煮瓷疵茨蔗藉仔滋
작 作昨酌爵灼芍雀鵲嚼綽勺
잔 殘盞棧潺
잠 潛暫蠶箴簪岑
잡 雜
장 長章場將壯丈張帳莊裝奬墻葬粧掌藏臟障腸匠杖漿璋薔蔣仗檣欌獎
재 才材財在栽再哉災裁載宰滓齋縡梓
쟁 爭錚諍
저 著貯低底抵沮狙箸苧菹詛這邸咀姐杵楮渚猪疽齟躇雎儲
적 的赤適敵笛滴摘寂籍賊跡蹟積績迪嫡狄謫炙
전 田全典前展戰電錢傳專轉殿佃剪塡奠栓煎甸癲箋箭篆纏詮輾銓顚顫澱
절 節絶切折竊截浙癤
점 店占點漸粘霑鮎
접 接蝶摺
정 丁頂停井正政定貞精情靜淨庭亭訂廷程征整汀玎町呈珵晶晸柾炡鼎鄭偵幀挺旌楨檉碇禎艇酊釘錠靖
제 弟第祭帝題除諸製提堤制際齊濟劑悌梯瑅啼臍薺蹄醍霽
조 兆早造鳥調朝助祖弔燥操照條潮租組彫措釣曺祚趙肇詔眺嘲遭槽漕爪稠粗糟繰藻凋阻雕
족 足族簇鏃
존 存尊
졸 卒拙猝
종 宗種鐘終從縱綜腫踪踵鍾琮淙慫悰
좌 左坐佐座挫
죄 罪
주 主注住朱宙走酒晝舟周株州洲柱奏珠鑄胄湊炷註疇駐紬呪嗾廚籌紂綢蛛誅躊輳酎澍週
죽 竹粥
준 準俊遵峻浚晙竣駿准濬雋樽蠢
줄 茁
중 中重衆仲
즉 卽則
즐 櫛
즙 汁葺
증 曾增證憎贈症蒸甑拯
지 只支枝止之知地指志至紙持池誌智遲旨沚址祉趾祗芝摯鋕脂咫枳漬蜘肢識
직 直職織稙稷
진 辰眞進盡振鎭陣陳珍震晋瑨瑱津秦塵疹診縉臻蔯賑嗔
질 質秩疾姪叱嫉帙桎窒膣蛭跌迭
짐 斟朕
집 集執輯什
징 徵懲澄
차 且次此借差車叉嗟嵯磋箚茶蹉遮
착 着錯捉搾窄鑿
찬 贊讚燦璨瓚纂鑽餐撰篡粲纘
찰 察札刹擦紮
참 參慘慙斬站讒讖僭塹懺
창 昌唱窓倉創蒼暢彰敞昶滄菖廠槍漲猖瘡脹艙
채 菜採彩債采埰寀蔡綵砦釵
책 責冊策柵
처 妻處悽凄
척 尺斥拓戚隻陟脊瘠滌擲刺
천 千天川泉淺賤踐遷薦釧喘擅闡
철 鐵哲徹喆澈撤轍綴凸
첨 尖添僉瞻沾簽籤詹諂甛
첩 妾帖捷疊牒貼諜輒
청 靑淸晴請聽廳菁
체 體替滯遞逮締諦涕切
초 初草招肖超抄礎秒哨焦楚椒炒硝蕉貂醋樵稍憔
촉 促燭觸蜀囑矗
촌 寸村忖
총 銃總聰叢塚寵悤摠蔥
촬 撮
최 最催崔
추 秋追推抽醜楸樞鄒錐錘墜椎芻趨酋鰍
축 丑祝畜蓄築逐縮軸蹴竺
춘 春椿瑃
출 出朮黜
충 充忠蟲衝沖衷
췌 悴萃贅膵
취 取吹就臭醉趣翠聚炊脆驟
측 側測惻
층 層
치 治致齒値置恥稚峙熾痔雉馳侈嗤幟緻癡
칙 則勅飭
친 親
칠 七漆柒
침 針侵浸寢沈枕砧鍼
칩 蟄
칭 稱秤
쾌 快夬
타 他打妥墮唾惰舵陀駝楕
탁 托濁濯卓琢擢託鐸拓度
탄 炭歎彈誕呑坦憚灘綻
탈 脫奪
탐 探貪耽
탑 塔搭榻
탕 湯宕蕩
태 太泰怠殆態汰兌台胎颱苔跆笞
택 宅澤擇
탱 撑
토 土吐討兎
통 通統痛桶筒慟洞
퇴 退堆槌腿頹推
투 投透鬪妬套
특 特
파 破波派播罷頗把巴芭琶坡婆杷爬跛擺
판 判板販版阪坂辦瓣
팔 八叭
패 貝敗覇浿牌佩唄悖沛狽稗霸
팽 彭澎膨烹
편 片便篇編遍偏扁鞭騙
폄 貶
평 平評坪枰萍
폐 閉肺廢弊蔽幣斃陛
포 布抱包胞飽浦捕葡褒砲鋪怖抛匍庖泡疱脯苞蒲袍逋哺圃暴
폭 暴爆幅曝瀑
표 表票標漂杓豹飄剽慓瓢
품 品稟
풍 風楓豊諷馮
피 皮彼疲被避披陂
필 必匹筆畢弼珌苾泌
핍 乏逼
하 下夏賀何河荷霞瑕蝦遐鰕廈
학 學鶴虐謔壑瘧
한 閑寒恨限韓漢旱汗翰悍澣瀚罕
할 割轄
함 咸含陷函涵艦銜檻緘喊鹹
합 合哈盒蛤閤
항 恒巷港項抗航亢沆姮缸肛行降
해 害海亥解奚該偕楷諧骸懈咳垓孩邂駭蟹
핵 核劾
행 行幸杏荇
향 向香鄕響享嚮珦饗鄉
허 虛許墟噓
헌 軒憲獻
헐 歇
험 險驗
혁 革赫爀奕
현 現賢玄絃縣懸顯弦峴晛泫炫玹鉉眩絢見
혈 血穴頁孑
혐 嫌
협 協脅峽挾狹頰浹
형 兄刑形亨螢衡型邢炯瑩瀅馨荊珩熒
혜 惠慧兮彗蕙譿鞋
호 戶乎呼好虎號湖互胡浩毫豪護昊晧皓澔灝祜壕濠狐琥糊縞弧扈瑚蒿鎬壺
혹 或惑酷
혼 婚混昏魂渾
홀 忽惚笏
홍 紅洪弘鴻泓哄虹訌
화 火化花貨和話畫華禾禍樺嬅靴
확 確穫擴攫
환 歡患丸換環還喚奐渙煥晥桓鰥幻宦驩
활 活滑闊猾
황 黃皇況荒凰晃滉煌篁遑隍惶慌徨恍
회 回會悔懷灰恢晦檜淮繪膾茴蛔誨廻徊匯
획 獲劃畫
횡 橫宖
효 孝效曉爻驍嚆哮梟酵
후 後厚侯候喉朽后吼嗅逅煦
훈 訓勳薰熏壎燻
훙 薨
훤 喧暄煊萱
훼 毁卉喙
휘 揮輝徽暉彙諱麾
휴 休携畦烋庥虧
휼 恤譎
흉 凶胸兇匈洶
흑 黑
흔 痕欣炘昕
흘 屹吃紇訖
흠 欠欽歆
흡 吸恰洽翕
흥 興
희 希喜稀戲噫姬熙熹禧羲憙晞曦嬉犧
힐 詰
"""

# Order of readings for characters with several readings (most common first).
# Each reading listed here must also be in CURATED.
MULTI = """
樂 락악요
說 설세열
度 도탁
便 편변
金 금김
行 행항
復 복부
更 경갱
讀 독두
惡 악오
率 률솔
北 북배
降 강항
省 성생
殺 살쇄
數 수삭
易 역이
識 식지
切 절체
參 참삼
宿 숙수
洞 동통
則 칙즉
推 추퇴
車 차거
不 불부
見 견현
索 색삭
塞 색새
拓 척탁
沈 침심
拾 습십
什 십집
葉 엽섭
茶 다차
宅 택댁
刺 자척
炙 자적
暴 폭포
布 포보
畫 화획
龜 귀구균
丹 단란
單 단선
否 부비
若 약야
辰 진신
泌 비필
隸 례예
"""

# Real readings that KS X 1001 gives no slot of their own (not used as anchors).
NO_KS_SLOT = {
    ("單", "선"), ("布", "보"), ("否", "비"), ("宿", "수"), ("則", "즉"),
    ("推", "퇴"), ("隸", "례"),
}

# simplified Chinese / Japanese shinjitai form -> traditional form (pairs)
VARIANTS = """
数數 据據 结結 确確 认認 处處 会會 报報 问問 题題 统統 发發 现現 实實 际際 经經 济濟 学學 国國 对對
应應 该該 进進 关關 说說 时時 间間 们們 这這 个個 为爲 与與 业業 务務 产產 东東 车車 门門 长長 开開
见見 电電 话話 识識 让讓 还還 边邊 过過 运運 动動 写寫 习習 书書 买買 卖賣 读讀 讲講 记記 语語 调調
查査 设設 计計 网網 络絡 资資 质質 类類 价價 值値 变變 检檢 测測 输輸 显顯 选選 择擇 状狀 态態 环環
条條 构構 单單 总總 软軟 储儲 页頁 链鏈 错錯 误誤 帮幫 机機 划劃 规規 则則 标標 准準 区區 级級 线線
层層 场場 号號 员員 历歷 视視 图圖 销銷 额額 费費 润潤 负負 债債 权權 营營 绩績 项項 执執 预預 览覽
导導 领領 职職 责責 验驗 证證 签簽 订訂 货貨 库庫 仓倉 户戶 满滿 评評 论論 馈饋 周週 华華 汉漢 韩韓
农農 医醫 药藥 疗療 卫衛 师師 试試 课課 练練 贸貿 银銀 币幣 汇匯 涨漲 购購 补補 贴貼 奖獎 励勵 监監
审審 许許 册冊 码碼 传傳 备備 参參 属屬 协協 议議 节節 点點 钮鈕 档檔 爱愛 儿兒 尔爾 乐樂 乡鄉 亲親
从從 众衆 优優 伤傷 体體 余餘 来來 极極 杂雜 杀殺 杨楊 枪槍 样樣 桥橋 梦夢 欢歡 气氣 汤湯 沟溝 没沒
浅淺 浓濃 湾灣 灭滅 灯燈 灵靈 炼煉 热熱 无無 犹猶 独獨 画畫 畅暢 盖蓋 盘盤 矿鑛 础礎 种種 积積 称稱
稳穩 穷窮 竞競 笔筆 简簡 粮糧 纪紀 约約 纯純 纳納 纸紙 纹紋 组組 细細 织織 终終 绘繪 给給 绝絶 继繼
续續 维維 综綜 绿綠 缘緣 编編 缩縮 罗羅 联聯 肠腸 脑腦 舰艦 艺藝 获獲 虽雖 装裝 观觀 觉覺 讨討 训訓
访訪 诉訴 词詞 译譯 诗詩 诚誠 询詢 详詳 请請 诸諸 谁誰 谈談 谋謀 谓謂 谢謝 贝貝 贡貢 财財 贤賢 败敗
贩販 贫貧 贯貫 贵貴 贷貸 贺賀 赋賦 赏賞 赔賠 赞贊 赠贈 赵趙 轨軌 转轉 轮輪 轻輕 载載 较較 辅輔 辆輛
辈輩 辞辭 达達 迁遷 远遠 违違 连連 迟遲 递遞 逻邏 遗遺 邮郵 邻隣 郑鄭 释釋 钟鐘 钢鋼 钱錢 铁鐵 锁鎖
锦錦 镇鎭 闭閉 闲閑 闻聞 阅閱 阔闊 队隊 阳陽 阴陰 阶階 陆陸 陈陳 险險 随隨 隐隱 难難 雾霧 静靜 顶頂
顺順 须須 顾顧 频頻 颜顔 风風 飞飛 饭飯 饮飮 馆館 马馬 驱驅 骑騎 鱼魚 鲜鮮 鸟鳥 鸡鷄 黄黃 齐齊 龙龍
龟龜 亚亞 严嚴 丰豊 临臨 举擧 义義 乌烏 乱亂 争爭 亏虧 亿億 仅僅 仪儀 伟偉 伪僞 俭儉 倾傾 偿償 党黨
兰蘭 兴興 养養 兽獸 军軍 冲衝 决決 况況 冻凍 净淨 凉涼 减減 凤鳳 击擊 创創 别別 剂劑 剑劍 剧劇 劝勸
办辦 劳勞 势勢 勋勳 厅廳 压壓 厌厭 县縣 双雙 叙敍 叶葉 叹歎 启啓 呜嗚 响響 唤喚 团團 园園 围圍 圆圓
圣聖 坏壞 块塊 坚堅 坛壇 坟墳 垒壘 复復 夺奪 奋奮 妇婦 娱娛 婴嬰 宁寧 宝寶 宪憲 宽寬 宾賓 寻尋 寿壽
将將 尘塵 尝嘗 岁歲 岛島 岭嶺 岳嶽 峡峽 帅帥 帐帳 带帶 广廣 庄莊 庆慶 庙廟 废廢 异異 弃棄 张張 弹彈
强強 归歸 当當 录錄 彻徹 径徑 忆憶 忧憂 怀懷 怜憐 恋戀 恶惡 惊驚 惧懼 惨慘 惯慣 愤憤 愿願 战戰 扩擴
扫掃 扬揚 扰擾 抚撫 护護 担擔 拟擬 拥擁 挥揮 损損 换換 摄攝 摆擺 敌敵 斋齋 断斷 旧舊 晓曉 暂暫 术術
杰傑 枫楓 树樹 栋棟 栏欄 欧歐 残殘 毕畢 污汚 泪淚 泽澤 洁潔 涛濤 涩澁 渐漸 温溫 湿濕 滞滯 滩灘 潜潛
灾災 炉爐 烂爛 烛燭 烟煙 烦煩 烧燒 焕煥 爷爺 牵牽 狱獄 狭狹 猎獵 献獻 琼瓊 盏盞 盐鹽 盗盜 矫矯 硕碩
礼禮 祸禍 离離 窃竊 笼籠 筑築 筹籌 紧緊 纠糾 红紅 纤纖 纲綱 纵縱 纷紛 纺紡 绅紳 绕繞 绪緖 缓緩 罚罰
罢罷 聪聰 肃肅 肤膚 胁脅 胆膽 脉脈 脏臟 舆輿 艰艱 苏蘇 荐薦 荣榮 莹瑩 蓝藍 虑慮 虚虛 虫蟲 袭襲 触觸
誉譽 讯訊 讳諱 讼訟 诺諾 谊誼 谱譜 贪貪 赌賭 赖賴 赛賽 跃躍 践踐 辩辯 迈邁 适適 鉴鑑 键鍵 顿頓 饱飽
驻駐 鸣鳴 齿齒 龄齡 计計 务務 刘劉 邓鄧 孙孫 吴吳 冯馮 卢盧 叶葉 苏蘇 杨楊
気氣 発發 実實 経經 済濟 単單 価價 図圖 様樣 広廣 売賣 読讀 歩步 対對 応應 変變 楽樂 薬藥 区區 駅驛
鉄鐵 戦戰 権權 声聲 処處 拡擴 継繼 続續 総總 収收 証證 険險 験驗 検檢 両兩 満滿 営營 労勞 円圓 関關
県縣 挙擧 覚覺 観觀 歓歡 勧勸 圧壓 囲圍 為爲 隠隱 栄榮 塩鹽 桜櫻 仮假 絵繪 壊壞 懐懷 殻殼 渇渴 巻卷
陥陷 寛寬 偽僞 戯戲 犠犧 拠據 峡峽 狭狹 郷鄕 暁曉 駆驅 恵惠 掲揭 渓溪 蛍螢 軽輕 鶏鷄 芸藝 撃擊 倹儉
剣劍 圏圈 顕顯 厳嚴 効效 鉱鑛 黒黑 砕碎 斎齋 剤劑 雑雜 参參 桟棧 蚕蠶 惨慘 賛贊 残殘 糸絲 歯齒 児兒
辞辭 湿濕 釈釋 寿壽 従從 渋澁 獣獸 縦縱 粛肅 叙敍 将將 焼燒 奨奬 乗乘 浄淨 剰剩 畳疊 縄繩 壌壤 嬢孃
譲讓 醸釀 嘱囑 寝寢 慎愼 真眞 尽盡 粋粹 酔醉 穂穗 髄髓 枢樞 斉齊 専專 銭錢 繊纖 禅禪 壮壯 荘莊 捜搜
挿揷 巣巢 騒騷 増增 臓臟 蔵藏 即卽 堕墮 帯帶 滞滯 台臺 択擇 沢澤 弾彈 遅遲 痴癡 昼晝 鋳鑄 庁廳 徴徵
聴聽 鎮鎭 逓遞 転轉 伝傳 稲稻 闘鬪 徳德 届屆 弐貳 悩惱 覇霸 拝拜 廃廢 麦麥 髪髮 抜拔 蛮蠻 浜濱 瓶甁
払拂 仏佛 併倂 並竝 辺邊 弁辯 舗鋪 翻飜 毎每 万萬 黙默 訳譯 予豫 謡謠 揺搖 頼賴 乱亂 覧覽 竜龍 猟獵
緑綠 涙淚 塁壘 礼禮 励勵 戻戾 霊靈 齢齡 暦曆 歴歷 恋戀 錬鍊 炉爐 楼樓 郎郞 録錄 湾灣 欠缺 働動 姫姬
将將 隣隣 鬱鬱 晩晩 黄黃
"""


def _is_hangul(s: str) -> bool:
    return len(s) == 1 and "가" <= s <= "힣"


def _is_ideograph(c: str) -> bool:
    o = ord(c)
    return 0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF or 0xF900 <= o <= 0xFAFF


def dueum(r: str) -> str:
    """The 두음법칙 form of a reading (리 -> 이, 력 -> 역, 로 -> 노, 녀 -> 여)."""
    o = ord(r) - 0xAC00
    ini, vow, fin = o // 588, (o % 588) // 28, o % 28
    iy = vow in (2, 3, 6, 7, 12, 17, 20)  # ㅑ ㅒ ㅕ ㅖ ㅛ ㅠ ㅣ
    if ini == 5:  # ㄹ
        ini = 11 if iy else 2  # ㅇ / ㄴ
    elif ini == 2 and iy:  # ㄴ
        ini = 11
    return chr(0xAC00 + ini * 588 + vow * 28 + fin)


def parse_curated() -> dict[str, list[str]]:
    """char -> readings, MULTI order first, then order of appearance."""
    readings: dict[str, list[str]] = {}
    for line in CURATED.strip().splitlines():
        reading, chars = line.split(None, 1)
        assert _is_hangul(reading), line
        for c in "".join(chars.split()):
            assert _is_ideograph(c), (line, c)
            lst = readings.setdefault(c, [])
            if reading not in lst:
                lst.append(reading)
    for line in MULTI.strip().splitlines():
        c, rs = line.split()
        order = list(rs)
        have = readings.get(c, [])
        missing = [r for r in order if r not in have]
        assert not missing, f"MULTI {c}: {missing} not in CURATED"
        readings[c] = order + [r for r in have if r not in order]
    return readings


def parse_variants() -> dict[str, str]:
    out: dict[str, str] = {}
    for tok in VARIANTS.split():
        assert len(tok) == 2, tok
        v, t = tok
        if v != t:
            out[v] = t
    return out


def ks_slots() -> list[str]:
    """The 4,888 KS X 1001 hanja in table order (compat ideographs kept)."""
    slots = []
    for hi in range(0xCA, 0xFE):
        for lo in range(0xA1, 0xFF):
            slots.append(bytes([hi, lo]).decode("cp949"))
    assert len(slots) == 4888
    return slots


def place(curated, slots):
    """Place curated (char, reading) pairs on KS X 1001 slots.

    Returns (anchors: slot -> reading, problems: list of str)."""
    by_char: dict[str, list[int]] = {}
    for i, c in enumerate(slots):
        by_char.setdefault(unicodedata.normalize("NFC", c), []).append(i)
    problems = []
    pairs = [(c, r) for c, rs in curated.items() for r in rs
             if c in by_char and (c, r) not in NO_KS_SLOT]
    # 1. unambiguous anchors: char with one slot and one reading
    single = [(by_char[c][0], r, c) for c, r in pairs
              if len(by_char[c]) == 1 and len(curated[c]) == 1]
    single.sort()
    # keep the longest non-decreasing subsequence of readings, report the rest
    keep = _longest_nondecreasing(single)
    good = [single[i] for i in keep]
    for i, (pos, r, c) in enumerate(single):
        if i not in keep:
            problems.append(f"order: {c} {r} at slot {pos}")
    gpos = [p for p, _, _ in good]
    grd = [r for _, r, _ in good]

    def window(r):
        lo_i = bisect.bisect_left(grd, r)
        hi_i = bisect.bisect_right(grd, r)
        lo = gpos[lo_i - 1] if lo_i > 0 else -1
        hi = gpos[hi_i] if hi_i < len(gpos) else len(slots)
        return lo, hi

    anchors: dict[int, tuple[str, str]] = {p: (r, c) for p, r, c in good}
    for c, r in pairs:
        if len(by_char[c]) == 1 and len(curated[c]) == 1:
            continue
        lo, hi = window(r)
        cand = [p for p in by_char[c] if lo < p < hi]
        if len(cand) != 1:
            problems.append(f"no slot: {c} {r} (slots {by_char[c]}, window {lo}..{hi})")
            continue
        p = cand[0]
        if p in anchors and anchors[p][0] != r:
            problems.append(f"clash: {c} {r} slot {p} already {anchors[p]}")
            continue
        anchors[p] = (r, c)
    # final monotone check
    seq = sorted(anchors.items())
    for (p1, (r1, c1)), (p2, (r2, c2)) in zip(seq, seq[1:]):
        if r1 > r2:
            problems.append(f"order: {c1} {r1}@{p1} > {c2} {r2}@{p2}")
    return {p: r for p, (r, _) in anchors.items()}, problems


def _longest_nondecreasing(items):
    """Indices of a longest subsequence with non-decreasing reading."""
    tails, tails_idx, prev = [], [], [-1] * len(items)
    for i, (_, r, _) in enumerate(items):
        j = bisect.bisect_right(tails, r)
        if j == len(tails):
            tails.append(r)
            tails_idx.append(i)
        else:
            tails[j] = r
            tails_idx[j] = i
        prev[i] = tails_idx[j - 1] if j > 0 else -1
    out, i = set(), tails_idx[-1] if tails_idx else -1
    while i >= 0:
        out.add(i)
        i = prev[i]
    return out


def interpolate(anchors, n):
    slot_reading = dict(anchors)
    seq = sorted(anchors.items())
    for (p1, r1), (p2, r2) in zip(seq, seq[1:]):
        if r1 == r2:
            for p in range(p1 + 1, p2):
                slot_reading[p] = r1
    return slot_reading


def build():
    curated = parse_curated()
    variants = parse_variants()
    slots = ks_slots()
    anchors, problems = place(curated, slots)
    if problems:
        print(f"{len(problems)} inconsistencies:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return None
    slot_reading = interpolate(anchors, len(slots))
    table: dict[str, list[str]] = {c: list(rs) for c, rs in curated.items()}
    for v, t in variants.items():
        rs = curated.get(t)
        assert rs, f"variant {v}{t}: {t} has no curated reading"
        lst = table.setdefault(v, [])
        lst += [r for r in rs if r not in lst]
    interp_new = 0
    for p, r in sorted(slot_reading.items()):
        c = slots[p]
        lst = table.setdefault(c, [])
        if not lst:
            interp_new += 1
        if r not in lst:
            lst.append(r)
    # second pass, so a 두음법칙 slot (노 before 로) never beats the real one
    for p, r in sorted(slot_reading.items()):
        c = slots[p]
        u = unicodedata.normalize("NFC", c)
        if u != c:  # compat slot: the unified char also has this reading,
            lu = table.setdefault(u, [])  # unless it is only the 두음법칙
            if r not in lu and not any(dueum(x) == r for x in lu):  # form
                lu.append(r)
    stats = {
        "curated": len(curated),
        "variants": len([v for v in variants if v not in curated]),
        "anchors": len(anchors),
        "slots_with_reading": len(slot_reading),
        "interpolated_new_chars": interp_new,
        "total": len(table),
    }
    return table, stats


def main():
    res = build()
    if res is None:
        sys.exit(1)
    table, stats = res
    lines = [
        "# Hanja -> Korean readings (first = most common; original form, before 두음법칙)."
        " Curated list + KS X 1001 reading-order interpolation;"
        " regenerate with exe/koguard_hanja.py",
    ]
    for c in sorted(table, key=ord):
        rs = table[c]
        assert _is_ideograph(c) and rs and all(_is_hangul(r) for r in rs), (c, rs)
        lines.append(f"{c}\t{','.join(rs)}")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(stats, f"{OUT.stat().st_size} bytes -> {OUT}")


if __name__ == "__main__":
    main()
