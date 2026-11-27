import itertools

all_cities = {"AAT":"阿勒泰","ACX":"兴义","AEB":"百色","AKU":"阿克苏","AOG":"鞍山","AQG":"安庆","AVA":"安顺","AXF":"阿拉善左旗","BAV":"包头","BFJ":"毕节","BHY":"北海"
                ,"BJS":"北京","BPE":"秦皇岛","BPL":"博乐","BPX":"昌都","BSD":"保山","CAN":"广州","CDE":"承德","CGD":"常德","CGO":"郑州","CGQ":"长春","CHG":"朝阳","CIF":"赤峰"
                ,"CIH":"长治","CKG":"重庆","CSX":"长沙","CTU":"成都","CWJ":"沧源","CYI":"嘉义","CZX":"常州","DAT":"大同","DAX":"达县","DBC":"白城","DCY":"稻城","DDG":"丹东"
                ,"DIG":"香格里拉(迪庆)","DLC":"大连","DLU":"大理","DNH":"敦煌","DOY":"东营","DQA":"大庆","DSN":"鄂尔多斯","DYG":"张家界","EJN":"额济纳旗","ENH":"恩施"
                ,"ENY":"延安","ERL":"二连浩特","FOC":"福州","FUG":"阜阳","FUO":"佛山","FYJ":"抚远","GOQ":"格尔木","GYS":"广元","GYU":"固原","HAK":"海口","HDG":"邯郸"
                ,"HEK":"黑河","HET":"呼和浩特","HFE":"合肥","HGH":"杭州","HIA":"淮安","HJJ":"怀化","HKG":"香港","HLD":"海拉尔","HLH":"乌兰浩特","HMI":"哈密","HPG":"神农架"
                ,"HRB":"哈尔滨","HSN":"舟山","HTN":"和田","HUZ":"惠州","HYN":"台州","HZG":"汉中","HZH":"黎平","INC":"银川","IQM":"且末","IQN":"庆阳","JDZ":"景德镇"
                ,"JGD":"加格达奇","JGN":"嘉峪关","JGS":"井冈山","JHG":"西双版纳","JIC":"金昌","JIQ":"黔江","JIU":"九江","JJN":"晋江","JMJ":"澜沧","JMU":"佳木斯","JNG":"济宁"
                ,"JNZ":"锦州","JSJ":"建三江","JUH":"池州","JUZ":"衢州","JXA":"鸡西","JZH":"九寨沟","KCA":"库车","KGT":"康定","KHG":"喀什","KHN":"南昌","KJH":"凯里","KMG":"昆明"
                ,"KNH":"金门","KOW":"赣州","KRL":"库尔勒","KRY":"克拉玛依","KWE":"贵阳","KWL":"桂林","LCX":"龙岩","LDS":"伊春","LFQ":"临汾","LHW":"兰州","LJG":"丽江","LLB":"荔波"
                ,"LLF":"永州","LLV":"吕梁","LNJ":"临沧","LPF":"六盘水","LUM":"芒市","LXA":"拉萨","LYA":"洛阳","LYG":"连云港","LYI":"临沂","LZH":"柳州","LZO":"泸州"
                ,"LZY":"林芝","MDG":"牡丹江","MFK":"马祖","MFM":"澳门","MIG":"绵阳","MXZ":"梅州","NAO":"南充","NBS":"白山","NDG":"齐齐哈尔","NGB":"宁波","NGQ":"阿里"
                ,"NKG":"南京","NLH":"宁蒗","NNG":"南宁","NNY":"南阳","NTG":"南通","NZH":"满洲里","OHE":"漠河","PZI":"攀枝花","RHT":"阿拉善右旗","RIZ":"日照","RKZ":"日喀则"
                ,"RLK":"巴彦淖尔","SHA":"上海","SHE":"沈阳","SIA":"西安","SJW":"石家庄","SWA":"揭阳","SYM":"普洱","SYX":"三亚","SZX":"深圳","TAO":"青岛","TCG":"塔城","TCZ":"腾冲"
                ,"TEN":"铜仁","TGO":"通辽","THQ":"天水","TLQ":"吐鲁番","TNA":"济南","TSN":"天津","TVS":"唐山","TXN":"黄山","TYN":"太原","URC":"乌鲁木齐","UYN":"榆林","WEF":"潍坊"
                ,"WEH":"威海","WMT":"遵义(茅台)","WNH":"文山","WNZ":"温州","WUA":"乌海","WUH":"武汉","WUS":"武夷山","WUX":"无锡","WUZ":"梧州","WXN":"万州","XFN":"襄阳","XIC":"西昌"
                ,"XIL":"锡林浩特","XMN":"厦门","XNN":"西宁","XUZ":"徐州","YBP":"宜宾","YCU":"运城","YIC":"宜春","YIE":"阿尔山","YIH":"宜昌","YIN":"伊宁","YIW":"义乌","YNJ":"延吉"
                ,"YNT":"烟台","YNZ":"盐城","YTY":"扬州","YUS":"玉树","YZY":"张掖","ZAT":"昭通","ZHA":"湛江","ZHY":"中卫","ZQZ":"张家口","ZUH":"珠海","ZYI":"遵义(新舟)","KJI":"喀纳斯"}


# city = {"CAN":"广州","FUO":"佛山","ZUH":"珠海","CSX":"长沙","CTU":"成都","NDG":"齐齐哈尔","SHE":"沈阳","HRB":"哈尔滨","DQA":"大庆","CGQ":"长春"}
city = {"SZX":"深圳","HRB":"哈尔滨"}
# city = {"CAN":"广州","SJW":"石家庄","YTY":"扬州"}


city_value = list(city.items())

# 按项目已有城市代码分组，保留各平台采集使用的代码。
province_codes = {
    "北京": "BJS",
    "天津": "TSN",
    "上海": "SHA",
    "重庆": "CKG JIQ WXN",
    "河北": "BPE CDE HDG SJW TVS ZQZ",
    "山西": "CIH DAT LFQ LLV TYN YCU",
    "内蒙古": "AXF BAV CIF DSN EJN ERL HET HLD HLH NZH RHT RLK TGO WUA XIL YIE",
    "辽宁": "AOG CHG DDG DLC JNZ SHE",
    "吉林": "CGQ DBC NBS YNJ",
    "黑龙江": "DQA FYJ HEK HRB JGD JMU JSJ JXA LDS MDG NDG OHE",
    "江苏": "CZX HIA LYG NKG NTG WUX XUZ YNZ YTY",
    "浙江": "HGH HSN HYN JUZ NGB WNZ YIW",
    "安徽": "AQG FUG HFE JUH TXN",
    "福建": "FOC JJN LCX WUS XMN",
    "江西": "JDZ JGS JIU KHN KOW YIC",
    "山东": "DOY JNG LYI RIZ TAO TNA WEF WEH YNT",
    "河南": "CGO LYA NNY",
    "湖北": "ENH HPG WUH XFN YIH",
    "湖南": "CGD CSX DYG HJJ LLF",
    "广东": "CAN FUO HUZ MXZ SWA SZX ZHA ZUH",
    "广西": "AEB BHY KWL LZH NNG WUZ",
    "海南": "HAK SYX",
    "四川": "CTU DAX DCY GYS JZH KGT LZO MIG NAO PZI XIC YBP",
    "贵州": "ACX AVA BFJ HZH KJH KWE LLB LPF TEN WMT ZYI",
    "云南": "BSD CWJ DIG DLU JHG JMJ KMG LJG LNJ LUM NLH SYM TCZ WNH ZAT",
    "西藏": "BPX LXA LZY NGQ RKZ",
    "陕西": "ENY HZG SIA UYN",
    "甘肃": "DNH IQN JGN JIC LHW THQ YZY",
    "青海": "GOQ XNN YUS",
    "宁夏": "GYU INC ZHY",
    "新疆": "AAT AKU BPL HMI HTN IQM KCA KHG KJI KRL KRY TCG TLQ URC YIN",
    "香港": "HKG",
    "澳门": "MFM",
    "台湾": "CYI KNH MFK",
}


def grouped_cities():
    groups = [
        {"province": province, "cities": {code: all_cities[code] for code in codes.split()}}
        for province, codes in province_codes.items()
    ]
    grouped_codes = {code for group in groups for code in group["cities"]}
    ungrouped = {code: name for code, name in all_cities.items() if code not in grouped_codes}
    if ungrouped:
        groups.append({"province": "其他地区", "cities": ungrouped})
    return groups


def city_name():
        city_name = []
        for key in city:
                city_name.append(city[key])
        return city_name
def name_code(name=None,code=None):
        if name == None and code != None:
                return city[code]
        elif name != None and code == None:
                return list(city.keys())[list(city.values()).index(name)]

def depart_arrival():
        list_info = list(itertools.permutations(city_name(), 2))
        return list_info
