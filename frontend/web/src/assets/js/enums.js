PASSENGER_TYPE={ADULT:{code:"1",desc:"成人"},CHILD:{code:"2",desc:"儿童"},STUDENT:{code:"3",desc:"学生"}};
TRAIN_TYPE={G:{code:"G",desc:"高铁",priceRate:"1.2"},D:{code:"D",desc:"动车",priceRate:"1"},K:{code:"K",desc:"快速",priceRate:"0.8"}};
SEAT_TYPE={YDZ:{code:"1",desc:"一等座",price:"0.4"},EDZ:{code:"2",desc:"二等座",price:"0.3"},RW:{code:"3",desc:"软卧",price:"0.6"},YW:{code:"4",desc:"硬卧",price:"0.5"}};
SEAT_COL={YDZ_A:{code:"A",desc:"A",type:"1"},YDZ_C:{code:"C",desc:"C",type:"1"},YDZ_D:{code:"D",desc:"D",type:"1"},YDZ_F:{code:"F",desc:"F",type:"1"},EDZ_A:{code:"A",desc:"A",type:"2"},EDZ_B:{code:"B",desc:"B",type:"2"},EDZ_C:{code:"C",desc:"C",type:"2"},EDZ_D:{code:"D",desc:"D",type:"2"},EDZ_F:{code:"F",desc:"F",type:"2"}};

PASSENGER_TYPE_ARRAY=[{code:"1",desc:"成人"},{code:"2",desc:"儿童"},{code:"3",desc:"学生"}];
TRAIN_TYPE_ARRAY=[{code:"G",desc:"高铁",priceRate:"1.2"},{code:"D",desc:"动车",priceRate:"1"},{code:"K",desc:"快速",priceRate:"0.8"}];
SEAT_TYPE_ARRAY=[{code:"1",desc:"一等座",price:"0.4"},{code:"2",desc:"二等座",price:"0.3"},{code:"3",desc:"软卧",price:"0.6"},{code:"4",desc:"硬卧",price:"0.5"}];
SEAT_COL_ARRAY=[{code:"A",desc:"A",type:"1"},{code:"C",desc:"C",type:"1"},{code:"D",desc:"D",type:"1"},{code:"F",desc:"F",type:"1"},{code:"A",desc:"A",type:"2"},{code:"B",desc:"B",type:"2"},{code:"C",desc:"C",type:"2"},{code:"D",desc:"D",type:"2"},{code:"F",desc:"F",type:"2"}];
// 硬座复用有座预订流程；无座查询独立展示，不伪造物理座号。
SEAT_TYPE.YZ={code:"5",desc:"硬座",price:"0.15"};
SEAT_TYPE_ARRAY=Object.values(SEAT_TYPE);
Object.assign(TRAIN_TYPE,{C:{code:"C",desc:"城际"},T:{code:"T",desc:"特快"},Z:{code:"Z",desc:"直达"},P:{code:"P",desc:"普快"}});
TRAIN_TYPE_ARRAY=Object.values(TRAIN_TYPE);
