from dataclasses import dataclass, field
from hashlib import sha256
import json
import math
from typing import Mapping


class ContractError(ValueError):
    def __init__(self, label, issue=None):
        super().__init__(label if issue is None else f'{label}: {issue}')


class Conflict(ContractError):
    pass


class Missing(ContractError):
    pass


def encoded(value):
    wire = json.dumps(value,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    return wire


def fingerprint(body):
    return sha256(bytes(encoded(body),'utf8')).hexdigest()


def mapping(value, label):
    if not isinstance(value,dict):
        raise ContractError(label,'OBJECT_REQUIRED')
    return value


def text(value, label, limit=256, *, blank=False):
    if not isinstance(value,str):
        raise ContractError(label,'TEXT_REQUIRED')
    if len(value)>limit or not (blank or value.strip()):
        raise ContractError(label,'TEXT_REQUIRED')
    return value.strip()


def identifier(value, label):
    clean = text(value,label,80)
    if clean != value or any(not (char.isalnum() or char in '._:-') for char in clean):
        raise ContractError(label,'INVALID_IDENTIFIER')
    return clean


def integer(value, label, minimum=0, maximum=(1<<53)-1):
    if type(value) is not int or value<minimum or maximum<value:
        raise ContractError(label,'INVALID_INTEGER')
    return value


def number(value, label, minimum=0, maximum=1):
    if isinstance(value,bool) or not isinstance(value,(int,float)):
        raise ContractError(label,'INVALID_NUMBER')
    if not minimum<=value<=maximum or not math.isfinite(value):
        raise ContractError(label,'INVALID_NUMBER')
    return float(value)


def sequence(value, label, maximum):
    if type(value) is list and len(value)<=maximum:
        return value
    raise ContractError(label,'INVALID_LIST')


def strings(value, label, size=30):
    if not isinstance(value,(list,tuple)) or len(value)>size:
        raise ContractError(label,'INVALID_LIST')
    options = []
    for entry in value:
        stripped = text(entry,label)
        if stripped not in options:
            options.append(stripped)
    return tuple(options)


class Read:
    def __init__(self, document, scope):
        self.document = mapping(document,scope)

    def field(self, label, default, cast, *args, **kwargs):
        return cast(self.document.get(label,default),label,*args,**kwargs)

    def restricted(self, name, default=None):
        return self.field(name,default,identifier)

    def attributes(self, label, limit):
        pairings = self.field(label,{},mapping)
        if len(pairings)>limit:
            raise ContractError(label,'TOO_MANY_KEYS')
        return pairings

    def facets(self, max_labels):
        return {identifier(key,'dimension'):text(value,'label') for key,value in self.attributes('facets',max_labels).items()}


@dataclass(frozen=True)
class Request:
    query: str
    at: int
    region: str = 'central'
    actor: str = 'desk'
    roles: tuple = ()
    facets: Mapping = field(default_factory=dict)
    follow_up: str = ''
    limit: int = 5
    request_id: str = ''
    cursor: str = ''
    # 实际发货窗，与 at 同一整数时钟，区间 [starts, ends) 左闭右开。
    # 缺省时发货有效性回退到截单时刻 at 的点判语义。
    starts: int | None = None
    ends: int | None = None

    @classmethod
    def parse(cls, raw):
        body = Read(raw,'query payload')
        identity = body.restricted('request_id') if 'request_id' in body.document else ''
        starts = None
        ends = None
        if 'starts' in body.document or 'ends' in body.document:
            if 'starts' not in body.document or 'ends' not in body.document:
                raise ContractError('starts','SHIPPING_WINDOW_PAIR_REQUIRED')
            starts = integer(body.document['starts'], 'shipping window start')
            ends = integer(body.document['ends'], 'shipping window end')
        else:
            # 兼容显式发货窗数组写法：shipping_window / ship_window: [start, end]。
            alias_window = body.document.get('shipping_window', body.document.get('ship_window'))
            if isinstance(alias_window, list) and len(alias_window) == 2:
                starts = integer(alias_window[0], 'shipping window start')
                ends = integer(alias_window[1], 'shipping window end')
        if starts is not None and starts >= ends:
            raise ContractError('ends','INVERTED_SHIPPING_WINDOW')
        return cls(query=body.field('query','',text,512,blank=True),at=body.field('at',None,integer),
                   region=body.restricted('region','central'),actor=body.restricted('actor','desk'),
                   roles=body.field('roles',[],strings,16),facets=body.facets(16), request_id=identity,
                   limit=body.field('limit',5,integer,1,30),follow_up=body.field('follow_up','',text,256,blank=True),
                   cursor=body.field('cursor','',text,600,blank=True),starts=starts,ends=ends)


@dataclass(frozen=True)
class Candidate:
    key: str
    row: Mapping
    relevance: float
    evidence: tuple = ()
    signal: float = 1.0
    source: str = 'catalog'

    @property
    def score(self):
        return self.relevance*self.signal


def record(raw):
    scan = Read(raw,'catalog item')
    opens = scan.field('starts',0,integer)
    closing = scan.field('ends',(1<<53)-1,integer)
    if opens>=closing:
        raise ContractError('ends','EMPTY_WINDOW')
    details = scan.attributes('attributes',40)
    if len(encoded(details))>24000:
        raise ContractError('attributes','ATTRIBUTE_LIMIT')
    result = {'key':scan.restricted('key'),'revision':scan.field('revision',1,integer,1),
              'title':scan.field('title',None,text),'body':scan.field('body','',text,8000,blank=True),
              'group':scan.restricted('group','general'),'region':scan.restricted('region','central'),
              'roles':list(scan.field('roles',(),strings,24)),'tags':list(scan.field('tags',(),strings)),
              'facets':scan.facets(24),'attributes':details,'starts':opens,'ends':closing}
    return result
