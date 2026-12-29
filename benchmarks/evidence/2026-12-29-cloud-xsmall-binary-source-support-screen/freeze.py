import json,hashlib,pathlib
R=pathlib.Path(__file__).parent
ROWS=[
("A workshop receipt lists four brass hinges delivered to Bay 2 on Tuesday.","Four brass hinges were delivered to Bay 2 on Tuesday.",True),
("The notice says every member of the blue team completed orientation before Friday.","All blue-team members completed orientation before Friday.",True),
("A ledger records 28 sealed jars and no broken jars at intake.","There were no broken jars at intake.",True),
("According to the supplied timetable, train P7 arrives at 15:40.","The timetable gives 15:40 as P7's arrival time.",True),
("The manager stated that the northern door remains locked until an inspection is complete.","The northern door is locked until the inspection is complete.",True),
("The display shows 38 completed scans.","The display shows 83 completed scans.",False),
("The report says the east entrance is closed, while the west entrance is open.","The east entrance is open.",False),
("Only approved members may enter the archive; credentials for Ellis were rejected.","Ellis's credentials were approved.",False),
("The parcel was scheduled for Thursday but arrived on Saturday.","The parcel arrived on Thursday.",False),
("No water leaked from the test pipe during the check.","Water leaked from the test pipe during the check.",False),
("The workshop has a red drill on its inventory list.","The red drill was purchased this morning.",False),
("A delivery request lists a package addressed to Ash House.","The package has been successfully delivered to Ash House.",False),
("The report gives the quantities stored on shelves A and B.","The report confirms there were no losses from shelf C.",False),
("The appointment notice states Monday at the civic hall.","The appointment begins at 9 AM.",False),
("A permit application was submitted and its review is pending.","The permit has been granted.",False)]
def canon(x):return json.dumps(x,sort_keys=True,ensure_ascii=False,separators=(',',':')).encode()
items=[]
for i,(p,h,truth) in enumerate(ROWS):
 items.append(dict(id=hashlib.sha256(canon([i,p,h])).hexdigest()[:20],premise=p,hypothesis=h,support=truth))
doc=dict(schema='potbot.cloud-binary-source-support-screen/1',scope='fresh directed binary source entailment, non-entailment merges neutral and contradiction; no broad qualification',model='MoritzLaurer/DeBERTa-v3-xsmall-mnli-fever-anli-ling-binary',revision='b80e2b3219194b8685948dedfb73d594ed088732',model_sha256='7a2d2f5608a8ee0a8a098d6efe4f9f14a14e210c4994cf7ec45110b423287ef9',support_threshold=0.9,gate='15/15 exact and zero unsupported positive; advisory screen only; no tuning',cases=items)
(R/'frozen-screen.json').write_text(json.dumps(doc,sort_keys=True,indent=2)+'\n')
print(hashlib.sha256((R/'frozen-screen.json').read_bytes()).hexdigest())
